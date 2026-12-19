# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one collaborator instruction send tick from a launchd unit (OMN-27637).

The host installer's ``registry_module_tick`` runs ``python -m
omnimarket.nodes.node_collaborator_instruction_send_effect.runtime_collaborator_instruction_send_tick --state-dir <dir>``
with the bus read and append commands in the environment. The tick reads the MSG, ACK and STATUS rows of the lookback
window over the bus, asks the handler which instructions to send, sends each through the Slack publish node and appends one
STATUS row naming each send. ``last-run.json`` is written by every tick that finished (no refused read, send or append) and
never by a dry run, so a stale file is the fault. Exit: 0 done, 1 send or append refused, 2 unreadable ledger.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from os import environ as process_environment
from pathlib import Path

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.nodes.node_collaborator_instruction_send_effect.handlers.handler_collaborator_instruction_send import (
    DEFAULT_OVERLAY,
    STAMP,
    HandlerCollaboratorInstructionSend,
    load_settings,
)
from omnimarket.nodes.node_collaborator_instruction_send_effect.models.model_collaborator_instruction_send import (
    ModelCollaboratorInstructionSendRequest,
    ModelCollaboratorInstructionSendSettings,
)
from omnimarket.nodes.node_collaborator_instruction_send_effect.protocols.protocol_instruction_sender import (
    ProtocolInstructionSender,
    SlackPublishInstructionSender,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.protocols.protocol_bus_ledger_appender import (
    BusCommandLedgerAppender,
    ProtocolBusLedgerAppender,
)
from omnimarket.nodes.node_slack_publish_effect.handlers.handler_slack_publish_effect import (
    HandlerSlackPublishEffect,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)

EVIDENCE_FILE = "last-run.json"
OVERLAY_FILE_ENV = "ONEX_COLLABORATOR_INSTRUCTION_OVERLAY_FILE"


class LedgerUnreadError(RuntimeError):
    pass


def read_rows(
    settings: ModelCollaboratorInstructionSendSettings,
    now: datetime,
    port: ProtocolLedgerPointRead,
) -> list[str]:
    """The instruction rows, every row citing an id in re=, and this tick's own STATUS rows, each once."""
    since = now - timedelta(hours=settings.lookback_hours)
    reads = [
        (("MSG",), f"kind={settings.instruction_kind}"),
        (("MSG", "ACK"), "re="),
        (("STATUS",), f"lane={settings.lane}"),
    ]
    lines: list[str] = []
    for kinds, term in reads:
        cursor: str | None = None
        for _ in range(settings.ledger_max_pages):
            answer = port.read(
                ModelPointQuery(
                    query="rows",
                    since=since,
                    until=now + timedelta(seconds=1),
                    kinds=kinds,
                    term=term,
                    page_size=settings.ledger_page_size,
                    cursor=cursor,
                )
            )
            if answer.error:
                raise LedgerUnreadError(f"ledger read {kinds} {term}: {answer.error}")
            lines.extend(answer.lines)
            cursor = answer.next_cursor
            if not cursor:
                break
        else:
            raise LedgerUnreadError(f"ledger read {kinds} {term}: cursor still open")
    # One row can answer more than one read (an instruction that cites an earlier id in re=); count it once.
    return list(dict.fromkeys(lines))


def run_tick(
    settings: ModelCollaboratorInstructionSendSettings,
    handler: HandlerCollaboratorInstructionSend,
    port: ProtocolLedgerPointRead,
    sender: ProtocolInstructionSender,
    appender: ProtocolBusLedgerAppender,
    now: datetime,
    dry_run: bool,
) -> tuple[int, str, str]:
    """(exit code, log line, error message) of one tick."""
    try:
        lines = read_rows(settings, now, port)
    except LedgerUnreadError as error:
        return 2, "", str(error)
    result = handler.handle(
        ModelCollaboratorInstructionSendRequest(
            lines=tuple(lines), now=now.strftime(STAMP), settings=settings
        )
    )
    sent = 0
    failure = ""
    for plan in [] if dry_run else result.sends:
        outcome = sender.send(plan.channel, plan.text, plan.idempotency_key)
        if not outcome.ok:
            failure = f"send {plan.instruction_id}: {outcome.detail}"
            continue
        row = (
            f"{now.strftime(STAMP)} | STATUS | lane={settings.lane} | ticket={settings.ticket} "
            f"| actor={settings.actor} | model={settings.model} | sent={plan.instruction_id} "
            f"| collaborator={plan.collaborator} | slack_ts={outcome.ts or 'none'} "
            f"| instruction {plan.instruction_id} sent to {plan.collaborator} directly, "
            f"no operator answer in {settings.unanswered_window_seconds} s"
        )
        appended = appender.append(row)
        if not appended.ok:
            failure = f"append {plan.instruction_id}: {appended.detail}"
        sent += 1
    log = f"collaborator-instruction-send: read {len(lines)} rows, sent {sent}"
    return (1 if failure else 0), log, failure


def main(
    argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="onex-collaborator-instruction-send-tick")
    parser.add_argument(
        "--omni-home", help="Passed by the unit; the ledger is read over the bus"
    )
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    values = process_environment if env is None else env
    overlay = values.get(OVERLAY_FILE_ENV)
    settings = load_settings(Path(overlay) if overlay else DEFAULT_OVERLAY)
    read_argv = shlex.split(values.get(settings.ledger_read_command_env, ""))
    append_argv = shlex.split(values.get(settings.ledger_append_command_env, ""))
    host = values.get(settings.ledger_host_env, "").strip()
    if not read_argv or not append_argv or not host:
        sys.stderr.write(
            f"collaborator-instruction-send: {settings.ledger_read_command_env}, "
            f"{settings.ledger_append_command_env} and {settings.ledger_host_env} must all be set\n"
        )
        return 2
    now = (
        datetime.strptime(args.now, STAMP).replace(tzinfo=UTC)
        if args.now
        else datetime.now(UTC)
    )
    publisher = HandlerSlackPublishEffect()
    handler = HandlerCollaboratorInstructionSend()
    code, log, error = run_tick(
        settings,
        handler,
        CommandPointRead(read_argv, settings.ledger_page_timeout_seconds),
        SlackPublishInstructionSender(publisher),
        BusCommandLedgerAppender(
            append_argv, settings.lane, host, settings.appender_timeout_seconds
        ),
        now,
        args.dry_run,
    )
    if log:
        sys.stdout.write(log + "\n")
    if error:
        sys.stderr.write(f"collaborator-instruction-send: {error}\n")
    if code == 0 and not args.dry_run and args.state_dir:
        directory = Path(args.state_dir)
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / (EVIDENCE_FILE + ".tmp")
        temporary.write_text(
            json.dumps(
                {"state": "OK", "log_line": log, "written_at": now.strftime(STAMP)},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(directory / EVIDENCE_FILE)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
