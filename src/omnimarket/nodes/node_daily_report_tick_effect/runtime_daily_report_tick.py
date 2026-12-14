# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one daily report tick from a host timer unit (OMN-27562).

The host installer's ``registry_module_tick`` runs
``python -m omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick --omni-home <root> --state-dir <evidence dir>``.
``last-run.json`` is written only by a tick that finished, so a stale file is the fault. Exit codes: 0 done, 2 usage or
unreadable input.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_tick import (
    HandlerDailyReportTick,
    write_atomic,
)
from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportTickRequest,
)

EVIDENCE_FILE = "last-run.json"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onex-daily-report-tick")
    parser.add_argument(
        "--omni-home", dest="registry_root", default=os.environ.get("OMNI_HOME")
    )
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument("--reports-dir")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.registry_root:
        parser.error("--omni-home is required when OMNI_HOME is not set")
    result = HandlerDailyReportTick().handle(
        ModelDailyReportTickRequest(
            registry_root=args.registry_root,
            now=args.now,
            dry_run=args.dry_run,
            reports_dir=args.reports_dir,
        )
    )
    if result.log_line:
        sys.stdout.write(result.log_line + "\n")
    if result.error_message:
        sys.stderr.write(f"daily-report: {result.error_message}\n")
    if result.state == "OK" and args.state_dir and not args.dry_run:
        evidence = {
            "state": result.state,
            "date": result.date,
            "written": result.written,
            "written_at": args.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
        write_atomic(
            Path(args.state_dir) / EVIDENCE_FILE, json.dumps(evidence, indent=2) + "\n"
        )
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
