# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex work-ledger``: serve on a ledger host, send rows (OMN-20275), or request a PR handoff (OMN-20636)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import click
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import BaseModel, ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    event_type_for,
)
from omnimarket.delegated_test_loop.lane_bus import (
    BusKind,
    LabRunBusError,
    bound_lane_principal,
    open_lab_run_bus,
)
from omnimarket.events import topics
from omnimarket.handlers.bus_binding import outbox
from omnimarket.handlers.bus_binding.guard_ports import local_guard_ports
from omnimarket.handlers.bus_binding.select import (
    default_state_dir,
    open_bound_bus,
    positional_opener,
    replay_outbox,
)
from omnimarket.handlers.work_ledger_consume.writer_principal_option import (
    split_writer_principals as _writer_principals,
)
from omnimarket.lab_work.bus import _bytes, _subscribe
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.bus_binding import EnumBusBinding
from omnimarket.models.pr_handoff import (
    ModelPrHandoffAccepted,
    ModelPrHandoffFailed,
    ModelPrHandoffHandedOff,
    ModelPrHandoffRequested,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    export_command,
)
from omnimarket.nodes.node_work_ledger_append_effect.serve_ledger import serve_ledger
from omnimarket.work_ledger_bus.bus import (
    WorkLedgerAppendCaller,
    load_work_ledger_append_topics,
)


@click.group("work-ledger")
@click.pass_context
def work_ledger_group(ctx: click.Context) -> None:
    """Append exact lab-host rows to the ledger host over the declared bus."""
    ctx.ensure_object(dict)


work_ledger_group.add_command(export_command)


@work_ledger_group.command("serve")
@_with_bus_options
@click.option("--host-name", required=True)
@click.option(
    "--ledger",
    type=click.Path(dir_okay=False, path_type=Path),
    help="The ledger file of a serve that still has one.",
)
@click.option(
    "--append-command",
    help="Shell-quoted argv prefix, including the ledger path.",
)
@click.option(
    "--database-only",
    is_flag=True,
    help=(
        "Serve the ledger from the database alone, with no ledger file. More than one host may serve this way: "
        "the writers' commands are shared out between them and a host that dies is taken over (OMN-19609)."
    ),
)
@click.option(
    "--writer-principal",
    multiple=True,
    envvar="ONEX_WORK_LEDGER_WRITER_PRINCIPALS",
    callback=_writer_principals,
    help="Broker writer principal whose topic this host serves; may be repeated.",
)
@click.option(
    "--operator-principal",
    envvar="ONEX_WORK_LEDGER_OPERATOR_PRINCIPAL",
    help="Broker principal allowed to write operator rows and attributed to mirrored terminals.",
)
@click.option(
    "--operator-capture/--no-operator-capture",
    envvar="ONEX_WORK_LEDGER_OPERATOR_CAPTURE",
    default=False,
    show_default=True,
    help=(
        "Also record the operator's decisions and asks, taken from the content-capture "
        "topic, as rows on this ledger (OMN-20905)."
    ),
)
def serve_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    host_name: str,
    ledger: Path | None,
    append_command: str | None,
    database_only: bool,
    writer_principal: tuple[str, ...],
    operator_principal: str | None,
    operator_capture: bool,
) -> None:
    """Serve append commands: on the database alone, or with a ledger file and its local append command."""
    serve_ledger(
        open_bus=lambda: open_lab_run_bus(
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            omni_home=omnibase_path,
        ),
        bus_lane=bus_lane,
        host_name=host_name,
        ledger=ledger,
        append_command=append_command,
        database_only=database_only,
        writer_principal=writer_principal,
        operator_principal=operator_principal,
        operator_capture=operator_capture,
    )


@work_ledger_group.command("append")
@_with_bus_options
@click.option("--lane", required=True, help="Requesting lane (attribution).")
@click.option("--host", required=True, help="Requesting host (attribution).")
@click.option("--request-id", required=True, type=click.UUID)
@click.option(
    "--rows-file", default="-", type=click.Path(dir_okay=False, allow_dash=True)
)
@click.option(
    "--timeout-s",
    type=click.FloatRange(min=0, min_open=True),
    default=60.0,
    show_default=True,
)
@click.option("--principal", help="Writer principal for the in-memory bus only.")
@click.option(
    "--runtime",
    is_flag=True,
    help=(
        "Send to node_work_ledger_runtime_append_effect, the append node the ONEX runtime hosts, on the command topic its "
        "contract subscribes to (OMN-27843). The runtime's own broker login is the writer, so --principal is refused."
    ),
)
def append_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    lane: str,
    host: str,
    request_id: UUID,
    rows_file: str,
    timeout_s: float,
    principal: str | None,
    runtime: bool,
) -> None:
    """Send exact rows, print one JSON receipt and exit with the outcome."""
    if runtime and principal is not None:
        raise click.UsageError(
            "--runtime sends under the runtime's own broker login; --principal is not accepted with it"
        )
    if bus == "kafka" and principal is not None:
        raise click.UsageError(
            "the broker login is the writer identity; --principal is for the in-memory bus only"
        )
    if bus == "inmemory" and principal is None and not runtime:
        raise click.UsageError("append with the in-memory bus requires --principal")
    if principal is not None:
        try:
            load_work_ledger_append_topics().writer_command_topic(principal)
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
    try:
        with click.open_file(rows_file, "r", encoding="utf-8") as source:
            rows = source.read()
        request = ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=rows,
            requested_by_lane=lane,
            requesting_host=host,
            requested_at=datetime.now(UTC),
        )
    except (OSError, ValidationError) as exc:
        raise click.ClickException(str(exc)) from exc

    state_dir = default_state_dir()
    # OMN-20275: a retry of a row whose first attempt got no answer keeps that attempt's request id and rows,
    # so the serve answers duplicate and the acknowledgement does not repeat.
    request = outbox.first_attempt(state_dir, request)

    async def main() -> int:
        # OMN-20275: the lane overlay orders the bindings. A durable bus that fails its health read puts this
        # append in the local outbox (the in-memory binding has no ledger host), where the next healthy
        # command replays it under the same request id.
        async with open_bound_bus(
            open_bus=positional_opener(open_lab_run_bus),
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            workspace_root=omnibase_path,
            state_dir=state_dir,
            pending_outbox=lambda: outbox.pending_count(state_dir),
        ) as bound:
            if bound.decision.degraded:
                queued = outbox.queue_request(state_dir, request)
                click.echo(
                    json.dumps(
                        outbox.queued_receipt(queued, bound.decision), sort_keys=True
                    )
                )
                return 0
            caller = (
                WorkLedgerAppendCaller(bound.bus, runtime=True)
                if runtime
                else WorkLedgerAppendCaller(
                    bound.bus,
                    principal=principal
                    if principal is not None
                    else bound_lane_principal(),
                )
            )
            try:
                # The outbox holds requests of the writer-topic path; they replay through that caller, never this one.
                if bound.decision.binding is EnumBusBinding.DURABLE and not runtime:
                    replay = await replay_outbox(
                        bound,
                        state_dir,
                        lambda queued: caller.append(queued, timeout_s=timeout_s),
                        guard=local_guard_ports(state_dir),
                    )
                    if replay.replayed or replay.duplicates or replay.refused:
                        click.echo(
                            f"bus-binding outbox replayed={replay.replayed} duplicates={replay.duplicates} "
                            f"refused={replay.refused} remaining={replay.remaining}",
                            err=True,
                        )
                receipt = await outbox.send_once(
                    state_dir, request, caller.append, timeout_s
                )
            except TimeoutError:
                click.echo(
                    json.dumps(
                        {"status": "pending", "request_id": str(request.request_id)}
                    )
                )
                return 75
            finally:
                await caller.stop()
        click.echo(receipt.model_dump_json())
        if receipt.status is EnumWorkLedgerAppendStatus.ERROR:
            return 70
        return receipt.exit_code

    try:
        code = asyncio.run(main())
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    except LabRunBusError as exc:
        click.echo(f"bus: {exc}", err=True)
        code = 69
    sys.exit(code)


# OMN-20636: the answers a handoff request waits for, by the event's class name.
_HANDOFF_ANSWERS: dict[str, type[BaseModel]] = {
    topics.PR_HANDOFF_ACCEPTED_TOPIC_V1: ModelPrHandoffAccepted,
    topics.PR_HANDOFF_HANDED_OFF_TOPIC_V1: ModelPrHandoffHandedOff,
    topics.PR_HANDOFF_FAILED_TOPIC_V1: ModelPrHandoffFailed,
}


@work_ledger_group.command("handoff")
@_with_bus_options
@click.option(
    "--request-file",
    default="-",
    type=click.Path(dir_okay=False, allow_dash=True),
    help="One ModelPrHandoffRequested as JSON.",
)
@click.option(
    "--wait-s",
    type=click.FloatRange(min=0),
    default=30.0,
    show_default=True,
    help="How long to wait for the orchestrator's first answer; 0 publishes only.",
)
@click.option(
    "--settle-s",
    type=click.FloatRange(min=0),
    default=5.0,
    show_default=True,
    help=(
        "After an acceptance, how long to keep listening for a terminal: a refusal "
        "or a handoff decided in the same leg is published right behind it."
    ),
)
def handoff_command(
    omnibase_path: Path | None,
    bus: BusKind,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    request_file: str,
    wait_s: float,
    settle_s: float,
) -> None:
    """Publish one PR handoff request; print the orchestrator's answer as JSON.

    The answer printed is a terminal (handed off or failed) when one arrives
    within the wait, or within ``--settle-s`` of the acceptance; otherwise the
    acceptance, after which the orchestrator answers on the bus alone.

    The decision is node_pr_handoff_orchestrator's, on the PR watcher's live
    observations; this verb decides nothing. Exit 0 accepted or handed off,
    4 failed (the answer names the error_code), 75 no answer in time (the
    request is published and will be answered on the bus), 69 bus error.
    """
    try:
        with click.open_file(request_file, "r", encoding="utf-8") as source:
            request = ModelPrHandoffRequested.model_validate_json(source.read())
    except (OSError, ValidationError) as exc:
        raise click.ClickException(str(exc)) from exc

    async def main() -> int:
        async with open_lab_run_bus(
            bus=bus,
            lane=bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            omni_home=omnibase_path,
        ) as opened:
            answers: asyncio.Queue[tuple[str, BaseModel]] = asyncio.Queue()
            unsubscribes = []
            group = f"pr-handoff-request.{request.correlation_id.hex[:12]}"
            if wait_s > 0:
                for topic, model in _HANDOFF_ANSWERS.items():

                    async def on_message(
                        message: ProtocolBusMessage,
                        topic: str = topic,
                        model: type[BaseModel] = model,
                    ) -> None:
                        try:
                            raw = json.loads(message.value)
                            payload = raw.get("payload", raw)
                            answer = model.model_validate(payload)
                        except (ValueError, AttributeError):
                            return
                        if (
                            getattr(answer, "correlation_id", None)
                            == request.correlation_id
                        ):
                            await answers.put((topic, answer))

                    unsubscribes.append(
                        await _subscribe(opened, topic, on_message, group, "latest")
                    )
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=request.model_dump(mode="json"),
                correlation_id=request.correlation_id,
                event_type=event_type_for(topics.PR_HANDOFF_REQUESTED_TOPIC_V1),
                payload_type=ModelPrHandoffRequested.__name__,
            )
            try:
                await opened.publish(
                    topics.PR_HANDOFF_REQUESTED_TOPIC_V1,
                    request.handoff_key.encode("utf-8"),
                    _bytes(envelope),
                )
                if wait_s == 0:
                    click.echo(
                        json.dumps(
                            {
                                "status": "published",
                                "correlation_id": str(request.correlation_id),
                            }
                        )
                    )
                    return 0
                try:
                    topic, answer = await asyncio.wait_for(
                        answers.get(), timeout=wait_s
                    )
                    if isinstance(answer, ModelPrHandoffAccepted):
                        # The same leg may refuse or hand off right behind the
                        # acceptance; a lane told "accepted" must not miss it.
                        with contextlib.suppress(TimeoutError):
                            topic, answer = await asyncio.wait_for(
                                answers.get(), timeout=settle_s
                            )
                except TimeoutError:
                    click.echo(
                        json.dumps(
                            {
                                "status": "pending",
                                "correlation_id": str(request.correlation_id),
                            }
                        )
                    )
                    return 75
            finally:
                for unsubscribe in unsubscribes:
                    await unsubscribe()
        click.echo(
            json.dumps({"topic": topic, "answer": answer.model_dump(mode="json")})
        )
        return 4 if isinstance(answer, ModelPrHandoffFailed) else 0

    try:
        code = asyncio.run(main())
    except LabRunBusError as exc:
        click.echo(f"bus: {exc}", err=True)
        code = 69
    sys.exit(code)


def main() -> None:
    """The same group without the onex CLI."""
    work_ledger_group()


if __name__ == "__main__":
    main()
