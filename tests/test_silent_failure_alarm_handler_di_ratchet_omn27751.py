# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 of OMN-27751: the alarm handler stays inside the handler DI ratchet and loses lines.

The handler had 1769 lines at the merge base. Helpers move to sibling modules, so the handler
must be shorter than that, and its ratchet count must stay at or below 23.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HANDLER = (
    "src/omnimarket/nodes/node_silent_failure_alarm_effect/handlers/"
    "handler_silent_failure_alarm.py"
)
MERGE_BASE_HANDLER_LINES = 1769
RATCHET_CEILING = 23


def test_handler_di_baseline_count_stays_at_or_below_the_ceiling() -> None:
    rows = (REPO_ROOT / ".onex_ratchets/handler_di_baseline.txt").read_text()
    counts = [
        int(line.rsplit(" ", 1)[1])
        for line in rows.splitlines()
        if line.startswith(HANDLER + " ")
    ]
    assert len(counts) == 1
    assert counts[0] <= RATCHET_CEILING


def test_handler_di_baseline_handler_loses_lines_against_the_merge_base() -> None:
    lines = len((REPO_ROOT / HANDLER).read_text().splitlines())
    assert lines < MERGE_BASE_HANDLER_LINES, (
        f"handler has {lines} lines; the merge base had {MERGE_BASE_HANDLER_LINES}"
    )
