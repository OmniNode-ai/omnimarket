# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three criteria checks of OMN-28838, over invented reports only.

No real lane, host, person or private repository appears here. Each check is red while the
decision body of node_lane_declaration_line_compute is unfilled (it raises
NotImplementedError) and green once that body reads the rule of the ticket: a sentence that
only begins with a marker declares nothing, a damaged declaration stays unknown, and the
answers over the recorded shapes stay the same except the declared correction.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    final_lane_outcome,
    final_lane_withdrawn_by,
)

PROSE_BESIDE_ONE_DECLARATION = (
    "Work finished on the branch and the report is written.\n"
    "TERMINAL accepted (ledger row of the close). The lane is complete.\n"
    "LANE_RESULT outcome=done"
)
PROSE_QUEUED_BESIDE_ONE_DECLARATION = (
    "TERMINAL row is queued for the launching host to append.\n"
    "LANE_RESULT outcome=partial"
)

# Each damaged declaration stands beside one separate valid row, so a rule that ignores the
# damaged line would answer with the valid word and the check turns red.
DAMAGED_BESIDE_A_VALID_ROW = {
    "two-different-outcomes": "LANE_RESULT outcome=done\nLANE_RESULT outcome=partial",
    "two-outcome-cells": "LANE_RESULT outcome=done outcome=partial",
    "two-identical-outcome-cells": "LANE_RESULT outcome=done outcome=done",
    "unknown-word": "LANE_RESULT outcome=flown\nLANE_RESULT outcome=done",
    "empty-value": "LANE_RESULT outcome=\nLANE_RESULT outcome=done",
    "marker-line-without-a-cell": "LANE_RESULT\nLANE_RESULT outcome=done",
    "row-with-cells-but-no-outcome": "TERMINAL | lane=abc | host=h000 |\nLANE_RESULT outcome=done",
    "assignment-without-a-cell": "TERMINAL lane=abc\nLANE_RESULT outcome=done",
    "broken-quoting": "LANE_RESULT outcome=`done\nLANE_RESULT outcome=done",
}

# Invented reports standing for the recorded shapes of finished jobs. The expectations of
# the first six rows are the answers the merge base already gives; the last four are the
# declared corrections of the ticket (a prose sentence beside exactly one good declaration
# closes with the declared word, and a citation is read only outside inline code).
RECORDED_SHAPES = {
    "one-good-declaration": ("LANE_RESULT outcome=done", "done", None),
    "whole-report-json": ('{"outcome": "done"}', "done", None),
    "fenced-example-beside-one-declaration": (
        "```\nLANE_RESULT outcome=done\n```\nLANE_RESULT outcome=partial",
        "partial",
        None,
    ),
    "duplicate-json-key": (
        '{"outcome": "done", "outcome": "done"}',
        "unknown",
        None,
    ),
    "declaration-only-after-the-delegation-boundary": (
        "DELEGATION delegated=1 runs=5b1c0d52-1a2b-4c3d-8e4f-5a6b7c8d9e0f\n"
        "LANE_RESULT outcome=done",
        "unknown",
        None,
    ),
    "withdrawn-with-one-citation": (
        "LANE_RESULT outcome=withdrawn withdrawn-by=2026-12-30T19:17:48Z",
        "withdrawn",
        "2026-12-30T19:17:48Z",
    ),
    "prose-beside-one-declaration": (PROSE_BESIDE_ONE_DECLARATION, "done", None),
    "queued-prose-beside-one-declaration": (
        PROSE_QUEUED_BESIDE_ONE_DECLARATION,
        "partial",
        None,
    ),
    "quoted-only-citation-beside-withdrawn": (
        "LANE_RESULT outcome=withdrawn `a cited withdrawn-by=2026-12-30T19:17:48Z example`",
        "withdrawn",
        None,
    ),
    "quoted-outcome-example-only": (
        "TERMINAL `an example outcome=done inside a quote` stands here",
        "unknown",
        None,
    ),
    "prose-beside-withdrawn-citation": (
        "TERMINAL accepted (ledger row of the close). The lane is complete.\n"
        "LANE_RESULT outcome=withdrawn withdrawn-by=2026-12-30T19:17:48Z",
        "withdrawn",
        "2026-12-30T19:17:48Z",
    ),
    "one-real-and-one-quoted-citation": (
        "LANE_RESULT outcome=withdrawn withdrawn-by=2026-12-30T19:17:48Z "
        "`and withdrawn-by=2026-12-31T09:00:00Z quoted`",
        "withdrawn",
        "2026-12-30T19:17:48Z",
    ),
}


def test_prose_line_is_no_declaration_when_one_good_declaration_stands_beside_it() -> (
    None
):
    """AC1: a sentence that begins with a marker and carries no cell declares nothing."""
    assert final_lane_outcome(PROSE_BESIDE_ONE_DECLARATION) == "done"


def test_prose_line_is_no_declaration_keeps_a_partial_declaration() -> None:
    """AC1: the same reading holds for a queued-row sentence beside another word."""
    assert final_lane_outcome(PROSE_QUEUED_BESIDE_ONE_DECLARATION) == "partial"


@pytest.mark.parametrize("name", sorted(DAMAGED_BESIDE_A_VALID_ROW))
def test_damaged_declaration_stays_unknown(name: str) -> None:
    """AC2: a damaged or contradicting declaration still closes as unknown."""
    assert final_lane_outcome(DAMAGED_BESIDE_A_VALID_ROW[name]) == "unknown"


@pytest.mark.parametrize("name", sorted(RECORDED_SHAPES))
def test_recorded_reports_keep_their_answer(name: str) -> None:
    """AC3: over the recorded shapes every answer stays the same except the corrections."""
    report, outcome, citation = RECORDED_SHAPES[name]
    assert final_lane_outcome(report) == outcome
    assert final_lane_withdrawn_by(report) == citation
