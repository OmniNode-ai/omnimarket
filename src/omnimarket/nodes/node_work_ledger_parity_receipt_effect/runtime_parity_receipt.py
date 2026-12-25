# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the daily work-ledger parity receipt writer from a host unit (OMN-23251).

The host installer's ``registry_module_tick`` runs
``python -m omnimarket.nodes.node_work_ledger_parity_receipt_effect.runtime_parity_receipt --omni-home <root> --state-dir <evidence dir>``
hourly, the ledger path ``--ledger`` or ``ONEX_LEDGER_PARITY_FILE`` (an absolute path, no default), with ``ONEX_LEDGER_COMMAND`` (the proven ``onex-ledger`` command
line) in the environment, plus ``ONEX_LEDGER_PARITY_PYTHON`` and ``ONEX_LEDGER_PARITY_PG_PORT``. The database login (host, database, user and the
password's reference) is read from the settings store, never from a file or the unit's environment. Each run then writes
the daily table-to-topic receipt when it is owed (OMN-23153). Exit codes are the
unit's: 0 nothing owed or a receipt appended, 1 failed or not configured, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.work_ledger_day_rows import LiveDayRows
from omnimarket.nodes.node_friction_rollup_tick_effect.protocols.protocol_ledger_appender import (
    SubprocessLedgerAppender,
)
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.handlers.handler_parity_receipt import (
    HandlerParityReceipt,
)
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.models.model_parity_receipt import (
    ModelParityReceiptRequest,
)

LEDGER_VARIABLE = "ONEX_LEDGER_PARITY_FILE"
LEDGER_COMMAND_VARIABLE = "ONEX_LEDGER_COMMAND"
EVIDENCE_FILE = "last-run.json"
PYTHON_VARIABLE = "ONEX_LEDGER_PARITY_PYTHON"
PG_PORT_VARIABLE = "ONEX_LEDGER_PARITY_PG_PORT"
VERB_COMMAND_VARIABLE = "ONEX_LEDGER_PARITY_VERB_COMMAND"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onex-parity-receipt")
    parser.add_argument(
        "--omni-home", dest="registry_root", default=os.environ.get("OMNI_HOME")
    )
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument(
        "--ledger",
        help="Absolute path of the rolling work ledger; else ONEX_LEDGER_PARITY_FILE (no default)",
    )
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.registry_root:
        parser.error("--omni-home is required when OMNI_HOME is not set")
    ledger = args.ledger or os.environ.get(LEDGER_VARIABLE, "").strip()
    if not os.path.isabs(ledger):
        parser.error(
            f"--ledger or {LEDGER_VARIABLE} must be the absolute path of the rolling work ledger (no default)"
        )
    handler = HandlerParityReceipt()
    command = shlex.split(os.environ.get(LEDGER_COMMAND_VARIABLE, ""))
    if command:
        settings = handler.settings
        handler = HandlerParityReceipt(
            appender=SubprocessLedgerAppender(
                command, settings.appender_timeout_seconds
            )
        )
    result = handler.handle(
        request := ModelParityReceiptRequest(
            registry_root=args.registry_root,
            ledger_path=ledger,
            parity_python=os.environ.get(PYTHON_VARIABLE, ""),
            verb_command=os.environ.get(VERB_COMMAND_VARIABLE, ""),
            pg_port=os.environ.get(PG_PORT_VARIABLE, ""),
            now=args.now,
            dry_run=args.dry_run,
        )
    )
    # OMN-23153: after the parity receipt, so the day's verb comparison is in the ledger.
    daily = handler.write_daily_receipt(request, LiveDayRows)
    exit_code = max(result.exit_code, daily.exit_code)
    for outcome in (result, daily):
        sys.stdout.write(outcome.log_line + "\n")
        if outcome.error_message:
            sys.stderr.write(f"parity-receipt: {outcome.error_message}\n")
    # The evidence file is the parity receipt's, so a failed daily receipt does not hide it; the unit still exits 1.
    if result.exit_code == 0 and args.state_dir and not args.dry_run:
        evidence = {
            "state": result.state,
            "exit_code": result.exit_code,
            "day": result.day,
            "written_at": args.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "log_line": result.log_line,
            "daily_log_line": daily.log_line,
        }
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
        (Path(args.state_dir) / EVIDENCE_FILE).write_text(
            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
