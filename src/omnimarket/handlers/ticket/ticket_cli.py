# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex ticket``: guarded Linear operations over contract-declared bus topics.

Exit codes match SCM: 0 completed, 1 failed terminal, 2 usage, 69 bus
unavailable, 75 no terminal (unknown outcome; read before retrying).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from importlib import resources
from pathlib import Path
from typing import NoReturn
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import click
import yaml
from omnibase_core.models.ticket.model_ticket_draft import ModelTicketDraft
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_mapping_no_duplicates
from omnibase_infra.errors import InfraConnectionError
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.criterion_reading import ModelCriterionReadingRecordCommand
from omnimarket.models.model_ticket_io import (
    DEFAULT_SEARCH_LIMIT,
    MAX_SEARCH_LIMIT,
)
from omnimarket.models.scm import ModelScmTerminal, ModelScmTopics
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteRequest,
)
from omnimarket.occ_contract_pin import contract_pin_hashes


def load_ticket_topics(
    node: str = "node_linear_ticket_write_effect",
) -> ModelScmTopics:
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{node}")
        .joinpath("contract.yaml")
        .read_text()
    )
    dispatch = contract["runtime_dispatch"]
    return ModelScmTopics(
        command=dispatch["command_topic"], **dispatch["terminal_events"]
    )


_LANE_DECLARATION_FIX = (
    "export ONEX_WORKSPACE_CONFIG_ROOT=<config root holding config/lab/ci_bus_lanes.yaml> "
    "or pass --omnibase-path <workspace root>"
)


def _bus_unavailable_answer(
    correlation_id: UUID, exc: LabRunBusError | InfraConnectionError
) -> dict[str, str]:
    """The bus_unavailable terminal, naming why the bus could not be opened.

    A bus-opener refusal carries a message that names fields, files and
    variables only (never a credential), and a missing lane declaration is the
    one cause a host fixes itself, so its remedy is stated. A broker connection
    error keeps to its type name: its text can carry connection details.
    """
    answer = {"status": "bus_unavailable", "correlation_id": str(correlation_id)}
    if isinstance(exc, LabRunBusError):
        answer["detail"] = str(exc)
        if "ci_bus_lanes.yaml" in str(exc):
            answer["fix"] = _LANE_DECLARATION_FIX
    else:
        answer["detail"] = type(exc).__name__
    return answer


# A Done transition runs the done gate's verifier on the consumer, bounded at 540 s
# (done_write_verify_seconds, OMN-26927); its terminal, a completion or a refusal, comes after
# that run. The wait outlasts it, or the caller reads no_terminal for a refusal.
_DEFAULT_WAIT_S = {
    "create": 60.0,
    "read": 60.0,
    "read_batch": 120.0,
    "comment": 60.0,
    "transition": 570.0,
    "append_criteria": 60.0,
    "replace_criterion": 60.0,
    "remove_criterion": 60.0,
    "search": 60.0,
    "list_comments": 120.0,
}


@click.group("ticket")
@click.pass_context
def ticket_group(ctx: click.Context) -> None:
    """Create, read, search, comment on or transition Linear tickets over the event bus."""
    ctx.ensure_object(dict)


def _command(operation: str) -> click.Command:
    def command(
        lane: str,
        run: str | None,
        idempotency_key: str | None,
        timeout_s: float | None,
        **fields: object,
    ) -> None:
        if timeout_s is None:
            timeout_s = _DEFAULT_WAIT_S[operation]
        bus_opts = {
            name: fields.pop(name)
            for name in ("omnibase_path", "bus", "bus_lane", "kafka_bootstrap")
        }
        # read_bytes preserves CRLF and the caller's exact UTF-8 description/body.
        for name in ("description", "body", "line"):
            path = fields.pop(f"{name}_file", None)
            if path is not None:
                if fields.get(name):
                    raise click.UsageError(f"give --{name} or --{name}-file, not both")
                fields[name] = Path(str(path)).read_bytes().decode("utf-8")
        replacement_file = fields.pop("replacement_line_file", None)
        if replacement_file is not None:
            if fields.get("replacement_line"):
                raise click.UsageError(
                    "give --replacement-line or --replacement-line-file, not both"
                )
            fields["replacement_line"] = (
                Path(str(replacement_file)).read_bytes().decode("utf-8")
            )
        if operation in ("replace_criterion", "remove_criterion"):
            # A one-line file ends in one newline (LF or CRLF); the line is without it.
            for name in ("line", "replacement_line"):
                value = fields.get(name)
                if value is not None:
                    fields[name] = str(value).removesuffix("\n").removesuffix("\r")
        raw_ticket_ids = fields.get("ticket_ids")
        if isinstance(raw_ticket_ids, tuple):
            fields["ticket_ids"] = [str(item) for item in raw_ticket_ids]
        if "line" in fields:
            fields["criterion_line"] = fields.pop("line")
        if "label" in fields:
            fields["criterion_label"] = fields.pop("label")
        draft_path = fields.pop("draft_file", None)
        draft_id = fields.pop("draft_id", None)
        if draft_path is not None:
            path = Path(str(draft_path))
            try:
                draft = ModelTicketDraft.model_validate(
                    load_yaml_mapping_no_duplicates(
                        path.read_text(encoding="utf-8"), source=str(path)
                    )
                )
            except (OSError, ValueError, yaml.YAMLError) as exc:
                raise click.UsageError(f"invalid --draft file: {exc}") from exc
            fields["draft"] = draft.model_dump(mode="json")
            if draft_id is None:
                # Identical typed files retry the same draft across CLI invocations.
                # An explicit UUID can name an independently submitted copy.
                canonical = json.dumps(fields["draft"], sort_keys=True)
                draft_id = uuid5(NAMESPACE_URL, f"onex:ticket-draft:{canonical}")
        if draft_id is not None:
            fields["draft_id"] = str(draft_id)
        fields = {name: value for name, value in fields.items() if value is not None}
        identity = {
            "operation": operation,
            "requested_by_lane": lane,
            "requested_by_run": run,
            **fields,
        }
        key = (
            idempotency_key
            or hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        )
        correlation_id = uuid4()
        try:
            request = ModelTicketWriteRequest.model_validate(
                {**identity, "idempotency_key": key, "correlation_id": correlation_id}
            )
        except ValidationError as exc:
            raise click.UsageError(str(exc)) from exc

        def no_terminal(sent: UUID) -> str:
            return json.dumps(
                {
                    "status": "no_terminal",
                    "correlation_id": str(sent),
                    "idempotency_key": key,
                }
            )

        async def call() -> ModelScmTerminal:
            async with _open_bus(bus_opts) as opened:
                return await ScmBusCaller(opened).call_topics(
                    topics=load_ticket_topics(),
                    request=request,
                    correlation_id=correlation_id,
                    timeout_s=timeout_s,
                    exclude_unset=True,
                )

        def bus_unavailable(exc: LabRunBusError | InfraConnectionError) -> NoReturn:
            click.echo(
                json.dumps(
                    _bus_unavailable_answer(correlation_id, exc), sort_keys=False
                )
            )
            sys.exit(69)

        def unanswered() -> NoReturn:
            click.echo(no_terminal(correlation_id))
            sys.exit(75)

        def send_again() -> ModelScmTerminal:
            try:
                return asyncio.run(call())
            except TimeoutError:
                unanswered()
            except (LabRunBusError, InfraConnectionError) as exc:
                bus_unavailable(exc)

        try:
            terminal = asyncio.run(call())
        except TimeoutError:
            if operation != "transition":
                unanswered()
            # A transition can outlast the wait and still go through (OMN-26927).
            # Report it, then send it once more under the same idempotency key:
            # the write node answers it from the first run's record.
            click.echo(no_terminal(correlation_id), err=True)
            correlation_id = uuid4()
            request = request.model_copy(update={"correlation_id": correlation_id})
            terminal = send_again()
        except (LabRunBusError, InfraConnectionError) as exc:
            bus_unavailable(exc)
        click.echo(terminal.model_dump_json())
        sys.exit(1 if terminal.failed else 0)

    decorated = _with_bus_options(command)
    for option in (
        click.option("--lane", required=True, envvar="ONEX_LANE"),
        click.option("--run", default=None, envvar="ONEX_RUN_ID"),
        click.option("--idempotency-key", default=None),
        click.option("--timeout-s", default=None, type=click.FloatRange(min=0.1)),
        click.option("--dry-run", is_flag=True),
    ):
        decorated = option(decorated)
    if operation == "create":
        for option in (
            click.option("--title", help="Title for a free-text create."),
            click.option(
                "--draft",
                "draft_file",
                type=click.Path(exists=True, dir_okay=False),
                help="YAML file containing a typed ticket draft.",
            ),
            click.option(
                "--draft-id",
                type=click.UUID,
                help="Stable UUID to reuse on retry. Defaults to a UUID derived from the draft file.",
            ),
            click.option("--description", default=""),
            click.option(
                "--description-file", type=click.Path(exists=True, dir_okay=False)
            ),
            click.option("--parent", default=None),
            click.option("--repo", default=None),
            click.option("--team", default="Omninode"),
            click.option("--pillar", default=None),
        ):
            decorated = option(decorated)
    elif operation == "read_batch":
        decorated = click.argument("ticket_ids", nargs=-1, required=True)(decorated)
    elif operation == "search":
        decorated = click.argument("query")(decorated)
        decorated = click.option(
            "--state", default=None, help="Only tickets in this workflow state."
        )(decorated)
        decorated = click.option(
            "--parent",
            default=None,
            help="Only children of this ticket, e.g. OMN-1234.",
        )(decorated)
        decorated = click.option(
            "--assignee", default=None, help="Only tickets assigned to this name."
        )(decorated)
        decorated = click.option(
            "--team",
            default="Omninode",
            show_default=True,
            help="Linear team to search.",
        )(decorated)
        decorated = click.option(
            "--limit",
            default=DEFAULT_SEARCH_LIMIT,
            show_default=True,
            type=click.IntRange(1, MAX_SEARCH_LIMIT),
            help="Most tickets to return.",
        )(decorated)
    elif operation == "list_comments":
        decorated = click.option(
            "--since",
            required=True,
            help="Only comments created after this ISO instant.",
        )(decorated)
    else:
        decorated = click.argument("ticket_id")(decorated)
    if operation in ("read", "read_batch"):
        decorated = click.option(
            "--max-age-s",
            default=None,
            type=click.FloatRange(min=0),
            help="Accept a copy the node read at most this many seconds ago.",
        )(decorated)
    if operation == "comment":
        decorated = click.option("--body", default="")(decorated)
        decorated = click.option(
            "--body-file", type=click.Path(exists=True, dir_okay=False)
        )(decorated)
    if operation == "transition":
        decorated = click.option("--state", required=True)(decorated)
    if operation == "append_criteria":
        decorated = click.option(
            "--label", required=True, help="Criterion label, e.g. AC3."
        )(decorated)
        decorated = click.option("--line", default=None, help="The criterion line.")(
            decorated
        )
        decorated = click.option(
            "--line-file", type=click.Path(exists=True, dir_okay=False)
        )(decorated)
        decorated = click.option("--requesting-principal", default=None)(decorated)
    if operation in ("replace_criterion", "remove_criterion"):
        decorated = click.option(
            "--line", default=None, help="The exact current criterion line."
        )(decorated)
        decorated = click.option(
            "--line-file", type=click.Path(exists=True, dir_okay=False)
        )(decorated)
        decorated = click.option("--requesting-principal", default=None)(decorated)
    if operation == "replace_criterion":
        decorated = click.option(
            "--replacement-line", default=None, help="The line that takes its place."
        )(decorated)
        decorated = click.option(
            "--replacement-line-file", type=click.Path(exists=True, dir_okay=False)
        )(decorated)
    return click.command(operation.replace("_", "-"), help=_HELP[operation])(decorated)


_RECORD_NODE = "node_criterion_reading_record_effect"


def _record_wait_seconds() -> float:
    """How long to wait for the record node's answer, as its contract declares."""
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_RECORD_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return float(contract["runtime"]["reply_wait_seconds"])


def _reading_file(path: Path) -> dict[str, object]:
    """The reading as written, with the ticket, label and reader the command itself needs."""
    try:
        loaded = load_yaml_mapping_no_duplicates(
            path.read_text(encoding="utf-8"), source=str(path)
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise click.UsageError(f"invalid reading file: {exc}") from exc
    reading = {str(key): value for key, value in loaded.items()}
    if "criterion_hash" in reading:
        raise click.UsageError(
            "leave criterion_hash out: the command takes it from a live read of the ticket"
        )
    for name in ("ticket_id", "label", "reader_lane"):
        if not isinstance(reading.get(name), str) or not reading[name]:
            raise click.UsageError(f"the reading file names no {name}")
    return reading


@click.command(
    "record-reading",
    help="Record one lab reading of one ticket requirement from a YAML or JSON file.",
)
@click.argument("reading_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--timeout-s", default=None, type=click.FloatRange(min=0.1))
@_with_bus_options
def record_reading(
    reading_file: str, timeout_s: float | None, **bus_opts: object
) -> None:
    reading = _reading_file(Path(reading_file))
    ticket_id, label = str(reading["ticket_id"]), str(reading["label"])
    read_id = uuid4()
    try:
        read = ModelTicketWriteRequest.model_validate(
            {
                "operation": "read",
                "ticket_id": ticket_id,
                "requested_by_lane": reading["reader_lane"],
                "idempotency_key": str(read_id),
                "correlation_id": read_id,
            }
        )
    except ValidationError as exc:
        raise click.UsageError(str(exc)) from exc
    sent = read_id

    def refuse(reason: str, field: str, code: int = 1) -> NoReturn:
        click.echo(json.dumps({"reason": reason, "field": field}))
        sys.exit(code)

    async def call() -> ModelScmTerminal:
        nonlocal sent
        async with _open_bus(bus_opts) as opened:
            caller = ScmBusCaller(opened)
            ticket = await caller.call_topics(
                topics=load_ticket_topics(),
                request=read,
                correlation_id=read_id,
                timeout_s=timeout_s or _DEFAULT_WAIT_S["read"],
                exclude_unset=True,
            )
            if ticket.failed:
                return ticket
            result = ticket.payload.get("result")
            body = result.get("description_body") if isinstance(result, dict) else None
            digest = contract_pin_hashes(str(body or "")).get(label)
            if digest is None:
                refuse("criterion_not_on_ticket", "label")
            # The same reading sent twice keeps one key, so it is stored once.
            content = {**reading, "criterion_hash": digest}
            sent = uuid5(
                NAMESPACE_URL, json.dumps(content, sort_keys=True, default=str)
            )
            command = ModelCriterionReadingRecordCommand.model_validate(
                {
                    "correlation_id": sent,
                    "reading": json.loads(json.dumps(content, default=str)),
                }
            )
            return await caller.call_topics(
                topics=load_ticket_topics(_RECORD_NODE),
                request=command,
                correlation_id=sent,
                timeout_s=timeout_s or _record_wait_seconds(),
            )

    try:
        terminal = asyncio.run(call())
    except TimeoutError:
        click.echo(json.dumps({"status": "no_terminal", "correlation_id": str(sent)}))
        sys.exit(75)
    except (LabRunBusError, InfraConnectionError) as exc:
        click.echo(json.dumps(_bus_unavailable_answer(sent, exc), sort_keys=False))
        sys.exit(69)
    click.echo(terminal.model_dump_json())
    sys.exit(1 if terminal.failed else 0)


_HELP: dict[str, str] = {
    "create": "Create a ticket.",
    "read": "Read one ticket.",
    "read_batch": "Read several tickets in one request; an unreadable ticket is marked unread.",
    "comment": "Add a comment to a ticket.",
    "transition": "Move a ticket to another state.",
    "append_criteria": "Append one acceptance criterion line to a ticket.",
    "replace_criterion": "Replace one criterion line, named by its exact current text.",
    "remove_criterion": "Remove one criterion line, named by its exact current text.",
    "search": "Search tickets by text, with optional state, parent and assignee filters; the duplicate check before a create.",
    "list_comments": "List the comments created after --since: ticket, id and first line.",
}

for _operation in (
    "create",
    "read",
    "read_batch",
    "comment",
    "transition",
    "append_criteria",
    "replace_criterion",
    "remove_criterion",
    "search",
    "list_comments",
):
    ticket_group.add_command(_command(_operation))
ticket_group.add_command(record_reading)


if __name__ == "__main__":
    ticket_group()
