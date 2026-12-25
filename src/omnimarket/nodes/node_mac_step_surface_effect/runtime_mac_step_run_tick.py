# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one Mac-step run tick from a host unit (OMN-27861).

The host installer's ``registry_module_tick`` runs ``python -m omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_run_tick
--state-dir <evidence dir>`` every 300 s on the Mac, with the same ledger environment as the surfacing tick. One pass reads the day's
mac-step rows over the bus and runs ``run_open`` of HandlerMacStepSurface: each open mac-launchd step whose command is declared is run
once through the subprocess runner below and closed with a CLAIM and a TERMINAL. Exit codes: 0 done, 1 an append failed, 2 the ledger
could not be read or no appender is declared. ``--probe`` reads, runs and writes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnibase_core.container import ModelONEXContainer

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
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_run import (
    HandlerMacStepRun,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_run import (
    ModelMacStepRunOutcome,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface_tick import (
    ModelMacStepSurfaceTickSettings,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols import (
    ProtocolMacStepJudge,
    ProtocolMacStepRunHandler,
    ProtocolMacStepRunner,
)
from omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_surface_tick import (
    LedgerUnreadError,
    _Clock,
    read_rows,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)

_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge
_KEY_ProtocolMacStepRunHandler: type[Any] = ProtocolMacStepRunHandler
_KEY_ProtocolMacStepRunner: type[Any] = ProtocolMacStepRunner
EVIDENCE_FILE = "last-run.json"


class SubprocessExecutor:
    """Runs an argv with no shell and reports the host's one-minute load per core."""

    def run(self, argv: tuple[str, ...], *, timeout_s: float) -> ModelMacStepRunOutcome:
        try:
            done = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ModelMacStepRunOutcome(exit_code=124, output="timed out")
        except OSError as exc:
            return ModelMacStepRunOutcome(
                exit_code=127, output=f"{type(exc).__name__}: {exc}"
            )
        return ModelMacStepRunOutcome(
            exit_code=done.returncode, output=(done.stdout or "") + (done.stderr or "")
        )

    def load_per_core(self) -> float:
        return os.getloadavg()[0] / (os.cpu_count() or 1)


async def _container(
    appender: ProtocolLabFillStatusAppender, runner: ProtocolMacStepRunner
) -> ModelONEXContainer:
    container = ModelONEXContainer()
    registry = container.service_registry
    clock: ProtocolLabFillClock = _Clock()
    judge: ProtocolMacStepJudge = HandlerMacStep()
    await registry.register_instance(_KEY_ProtocolLabFillStatusAppender, appender)
    await registry.register_instance(_KEY_ProtocolLabFillClock, clock)
    await registry.register_instance(_KEY_ProtocolMacStepJudge, judge)
    await registry.register_instance(_KEY_ProtocolMacStepRunner, runner)
    await registry.register_instance(
        _KEY_ProtocolMacStepRunHandler,
        HandlerMacStepRun(container),
    )
    return container


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onex-mac-step-run-tick")
    parser.add_argument(
        "--omni-home", help="Registry root the installed unit passes; not read here"
    )
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument("--installer-script", default="adopt_merged.py")
    parser.add_argument("--host", default="")
    parser.add_argument(
        "--probe", action="store_true", help="Read, run and write nothing"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.probe:
        return 0
    settings = ModelMacStepSurfaceTickSettings()
    read_argv = shlex.split(settings.ledger_read_command)
    if not read_argv:
        sys.stderr.write(
            "mac-step-run: ONEX_LEDGER_BUS_READ_COMMAND is not set (fail fast, no default)\n"
        )
        return 2
    appender = appender_from_environment()
    if appender is None:
        sys.stderr.write("mac-step-run: no ledger bus append lane is declared\n")
        return 2
    now = (
        datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if args.now
        else datetime.now(UTC)
    )
    try:
        lines = read_rows(
            CommandPointRead(read_argv, settings.page_timeout_seconds),
            now=now,
            settings=settings,
        )
    except LedgerUnreadError as exc:
        sys.stdout.write(json.dumps({"state": "UNREAD", "error": str(exc)}) + "\n")
        return 2
    handler = HandlerMacStepSurface(
        asyncio.run(_container(appender, SubprocessExecutor()))
    )
    result = handler.handle(
        ModelMacStepSurfaceRequest(
            operation="run_open",
            ledger_lines=lines,
            now=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            host=args.host,
            installer_script=args.installer_script,
            gui_uid=os.getuid(),
            install_repos=tuple(
                r.strip() for r in settings.install_repos.split(",") if r.strip()
            ),
        )
    )
    evidence: dict[str, object] = {
        "state": "ERROR" if result.outcome == "error" else "OK",
        "outcome": result.outcome,
        "rows_read": len(lines),
        "run_step_ids": list(result.run_step_ids),
        "message": result.message,
    }
    sys.stdout.write(json.dumps(evidence, sort_keys=True) + "\n")
    code = 1 if result.outcome == "error" else 0
    if code == 0 and args.state_dir:
        evidence["written_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.state_dir) / EVIDENCE_FILE).write_text(
            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
