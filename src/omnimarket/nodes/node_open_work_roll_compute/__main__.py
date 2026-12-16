# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_open_work_roll_compute --table-file <tracker.md>`` (OMN-25981).

Reads the tracker table, optionally a ledger file (one row per line) and a JSON file mapping ``repo#n`` to a pull
request state (open, merged, closed), prints the unowned and NO-DATE rows, the UNREAD rows and one count line, and with
``--write`` writes the table back only when a row rolled.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_open_work_roll_compute.handlers.handler_open_work_roll import (
    HandlerOpenWorkRoll,
)
from omnimarket.nodes.node_open_work_roll_compute.models import (
    EnumPrState,
    ModelOpenWorkRollRequest,
)


def _rows(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")  # node-purity-ok: entry-point boundary
    return [line for line in text.splitlines() if line.strip()]


def main(argv: Sequence[str] | None, *, handler: HandlerOpenWorkRoll) -> int:
    parser = argparse.ArgumentParser(
        prog="node_open_work_roll_compute",
        description="Roll the due rows of the open-work tracker; print unowned, NO-DATE and UNREAD rows and a count line.",
    )
    parser.add_argument("--table-file", type=Path, required=True)
    parser.add_argument(
        "--ledger-file",
        type=Path,
        action="append",
        default=[],
        help="a ledger roll; repeat for the live roll and each archive roll",
    )
    parser.add_argument(
        "--queue-file",
        type=Path,
        help='the queue store read with reasons: {"counts": {...}, "reasons": {"<line>": "<state>: <reason>"}}',
    )
    parser.add_argument("--pr-states-file", type=Path)
    parser.add_argument("--now", help="read at this UTC stamp instead of the clock")
    parser.add_argument(
        "--write", action="store_true", help="write the table back when a row rolled"
    )
    args = parser.parse_args(argv)
    try:
        table_text = args.table_file.read_text(encoding="utf-8")
        ledger_rows = tuple(
            sorted(
                (row for path in args.ledger_file for row in _rows(path)),
                key=lambda row: row.split("|", 1)[0].strip(),
            )
        )
        queue_reasons = (
            {
                str(line): str(reason)
                for line, reason in json.loads(
                    args.queue_file.read_text(encoding="utf-8")
                )["reasons"].items()
            }
            if args.queue_file
            else {}
        )
        pr_states = (
            {
                ref: EnumPrState(state)
                for ref, state in json.loads(
                    args.pr_states_file.read_text(encoding="utf-8")
                ).items()
            }
            if args.pr_states_file
            else {}
        )
    except (OSError, ValueError, KeyError, AttributeError) as error:
        sys.stderr.write(f"open-work-roll: {error}\n")
        return 2
    now = args.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelOpenWorkRollRequest(
            table_text=table_text,
            ledger_rows=ledger_rows,
            ledger_unread_reason=("" if args.ledger_file else "no ledger file given"),
            pr_states=pr_states,
            queue_reasons=queue_reasons,
            sources=tuple(
                p.name
                for p in (
                    *args.ledger_file,
                    *([args.queue_file] if args.queue_file else []),
                )
            ),
            now=now,
        )
    )
    if args.write and result.rolled:
        args.table_file.write_text(result.table_text, encoding="utf-8")
    sys.stdout.write("\n".join(result.lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(None, handler=HandlerOpenWorkRoll()))
