# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A sentence that begins with TERMINAL declares no lane outcome (OMN-28838)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    final_lane_outcome,
    final_lane_withdrawn_by,
)

pytestmark = pytest.mark.unit

_RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "recorded_reports.json").read_text()
)
_STAMP = "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    "sentence",
    [
        "TERMINAL accepted (ledger_seq 1). The lane is complete.",
        "TERMINAL row is queued for the launching host to append.",
        "TERMINAL",
        "  TERMINAL readings:",
    ],
)
@pytest.mark.parametrize("sentence_first", [True, False])
def test_prose_line_is_no_declaration(sentence: str, sentence_first: bool) -> None:
    lines = [sentence, "LANE_RESULT outcome=done"]
    if not sentence_first:
        lines.reverse()
    assert final_lane_outcome("\n".join(lines)) == "done"


def test_prose_line_is_no_declaration_alone() -> None:
    assert final_lane_outcome("TERMINAL row is queued.") == "unknown"


def test_prose_line_is_no_declaration_for_the_withdrawal_citation() -> None:
    report = (
        f"TERMINAL row is queued.\nLANE_RESULT outcome=withdrawn withdrawn-by={_STAMP}"
    )
    assert final_lane_outcome(report) == "withdrawn"
    assert final_lane_withdrawn_by(report) == _STAMP


@pytest.mark.parametrize(
    "damaged",
    [
        # two different outcomes
        "LANE_RESULT outcome=done\nLANE_RESULT outcome=blocked",
        "LANE_RESULT outcome=done\nTERMINAL | lane=x | outcome=blocked",
        # two outcome= cells in one line
        "LANE_RESULT outcome=done outcome=done",
        "TERMINAL | outcome=done | outcome=blocked",
        # an unknown word
        "LANE_RESULT outcome=completed",
        "TERMINAL outcome=completed\nLANE_RESULT outcome=done",
        # a LANE_RESULT line without an outcome= cell
        "LANE_RESULT done",
        "LANE_RESULT: handed off, see below\nLANE_RESULT done\nLANE_RESULT outcome=done",
        "LANE_RESULT\nLANE_RESULT outcome=done",
        # a TERMINAL row with cells but without outcome=
        "TERMINAL | lane=x | done\nLANE_RESULT outcome=done",
        "TERMINAL lane=x done\nLANE_RESULT outcome=done",
        "TERMINAL | done\nLANE_RESULT outcome=done",
        "TERMINAL row is in the ledger (`rsd-check=NO-CHANGE`).\nLANE_RESULT outcome=done",
    ],
)
def test_damaged_declaration_stays_unknown(damaged: str) -> None:
    assert final_lane_outcome(damaged) == "unknown"


def test_recorded_reports_keep_their_answer() -> None:
    """Report skeletons of finished jobs: only the prose-sentence ones change."""
    wrong = [
        (row["report"], row["expected"], got)
        for row in _RECORDED
        if (got := final_lane_outcome(row["report"])) != row["expected"]
    ]
    assert wrong == []
    changed = [row for row in _RECORDED if row["recorded"] != row["expected"]]
    assert sum(row["jobs"] for row in changed) == 20
    assert {row["recorded"] for row in changed} == {"unknown"}
