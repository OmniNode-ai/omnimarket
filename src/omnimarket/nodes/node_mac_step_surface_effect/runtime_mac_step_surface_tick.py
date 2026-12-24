# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one Mac-step surfacing tick from a host unit (OMN-27737).

The host installer's ``registry_module_tick`` runs
``python -m omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_surface_tick --state-dir <evidence dir>`` with
``ONEX_LEDGER_BUS_READ_COMMAND`` (the paged bus read command), ``ONEX_LAB_FILL_LEDGER_BUS_LANE`` and ``OMNIBASE_PATH`` (the bus
append lane and the workspace root) in the environment. One pass reads the day's ``kind=mac-step`` STATUS rows, the CLAIMs that
name a step and the earlier surfacing MSGs, then runs ``surface_open`` of HandlerMacStepSurface, which appends one MSG to the
orchestrator per open step no earlier MSG names. ``last-run.json`` is written by every pass that finished, so a stale file is the
fault. Exit codes: 0 done, 1 an append failed, 2 the ledger could not be read or no appender is declared. ``--probe`` reads and
writes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnibase_core.container import ModelONEXContainer

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.nodes.node_lab_fill_effect.protocols import (
    ProtocolLabFillClock,
    ProtocolLabFillStatusAppender,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_adapters import (
    appender_from_environment,
)
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface_tick import (
    ModelMacStepSurfaceTickSettings,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols import (
    ProtocolMacStepJudge,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)

_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge
EVIDENCE_FILE = "last-run.json"
# Each read narrows to one row kind and one term: the open steps, the CLAIMs that take one, the MSGs that surfaced one.
READS: tuple[tuple[str, str], ...] = (
    ("STATUS", "kind=mac-step"),
    ("CLAIM", "item=mac-step:"),
    ("MSG", "kind=mac-step-surface"),
)


class LedgerUnreadError(RuntimeError):
    """A read did not reach its last page, so no step is judged from a short read."""


class _Clock:
    def now_epoch_s(self) -> float:
        return datetime.now(UTC).timestamp()

    def sleep(self, seconds: float) -> None:
        import time

        time.sleep(seconds)


def read_rows(
    source: ProtocolLedgerPointRead,
    *,
    now: datetime,
    settings: ModelMacStepSurfaceTickSettings,
) -> tuple[str, ...]:
    """Every row of the window the three reads name, page by page; a page that does not answer refuses."""
    since = now - timedelta(hours=settings.window_hours)
    until = now + timedelta(seconds=1)
    lines: set[str] = set()
    for kind, term in READS:
        cursor: str | None = None
        for _ in range(settings.max_pages):
            answer = source.read(
                ModelPointQuery(
                    query="rows",
                    since=since,
                    until=until,
                    kinds=(kind,),
                    term=term,
                    page_size=settings.page_size,
                    cursor=cursor,
                )
            )
            if answer.error:
                raise LedgerUnreadError(
                    f"the {kind} read did not answer: {answer.error}"
                )
            lines.update(answer.lines)
            cursor = answer.next_cursor
            if not cursor:
                break
        else:
            raise LedgerUnreadError(
                f"the {kind} read is still paging after {settings.max_pages} pages"
            )
    return tuple(sorted(lines))


async def _container(
    appender: ProtocolLabFillStatusAppender,
) -> ModelONEXContainer:
    container = ModelONEXContainer()
    registry = container.service_registry
    clock: ProtocolLabFillClock = _Clock()
    judge: ProtocolMacStepJudge = HandlerMacStep()
    await registry.register_instance(_KEY_ProtocolLabFillStatusAppender, appender)
    await registry.register_instance(_KEY_ProtocolLabFillClock, clock)
    await registry.register_instance(_KEY_ProtocolMacStepJudge, judge)
    return container


def run_tick(
    *,
    source: ProtocolLedgerPointRead,
    handler: HandlerMacStepSurface,
    settings: ModelMacStepSurfaceTickSettings,
    now: datetime,
) -> tuple[int, dict[str, object]]:
    """One pass: the exit code and the evidence it leaves."""
    try:
        lines = read_rows(source, now=now, settings=settings)
    except LedgerUnreadError as exc:
        return 2, {"state": "UNREAD", "error": str(exc)}
    result = handler.handle(
        ModelMacStepSurfaceRequest(
            operation="surface_open",
            ledger_lines=lines,
            now=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    )
    evidence: dict[str, object] = {
        "state": "ERROR" if result.outcome == "error" else "OK",
        "outcome": result.outcome,
        "rows_read": len(lines),
        "surfaced_step_ids": list(result.surfaced_step_ids),
        "message": result.message,
    }
    return (1 if result.outcome == "error" else 0), evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onex-mac-step-surface-tick")
    parser.add_argument(
        "--omni-home", help="Registry root the installed unit passes; not read here"
    )
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument(
        "--probe", action="store_true", help="Read nothing and write nothing"
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    settings: ModelMacStepSurfaceTickSettings | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.probe:
        return 0
    settings = settings or ModelMacStepSurfaceTickSettings()
    read_argv = shlex.split(settings.ledger_read_command)
    if not read_argv:
        sys.stderr.write(
            "mac-step-surface: ONEX_LEDGER_BUS_READ_COMMAND is not set (fail fast, no default)\n"
        )
        return 2
    appender = appender_from_environment()
    if appender is None:
        sys.stderr.write("mac-step-surface: no ledger bus append lane is declared\n")
        return 2
    now = (
        datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if args.now
        else datetime.now(UTC)
    )
    handler = HandlerMacStepSurface(asyncio.run(_container(appender)))
    code, evidence = run_tick(
        source=CommandPointRead(read_argv, settings.page_timeout_seconds),
        handler=handler,
        settings=settings,
        now=now,
    )
    sys.stdout.write(json.dumps(evidence, sort_keys=True) + "\n")
    if code == 0 and args.state_dir:
        evidence["written_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.state_dir) / EVIDENCE_FILE).write_text(
            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
