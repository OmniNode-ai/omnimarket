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

from omnimarket.enums.enum_declaration_reading import EnumDeclarationReading
from omnimarket.models.model_declaration_line import (
    ModelLaneDeclarationLineComputeRequest,
)
from omnimarket.models.remote_lane_close import LANE_OUTCOMES
from omnimarket.nodes.node_remote_lane_close_compute.container.container_declaration_line import (
    DECLARATION_LINE,
    DECLARATION_MARKERS,
)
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
    "broken-quoting-without-a-cell": "TERMINAL accepted `and open\nLANE_RESULT outcome=done",
    "loose-equals-sign-without-a-cell": "TERMINAL rows = 2\nLANE_RESULT outcome=done",
    "one-outcome-word-without-a-cell": "TERMINAL partial\nLANE_RESULT outcome=done",
    "another-separator-without-a-cell": "LANE_RESULT\u00a0accepted\nLANE_RESULT outcome=done",
    "another-separator-with-a-cell": "LANE_RESULT\u00a0outcome=blocked\nLANE_RESULT outcome=done",
    "a-second-outcome-in-code": "LANE_RESULT outcome=done `was outcome=blocked`",
}

# Invented reports standing for the recorded shapes of finished jobs. The expectations of
# every row are the answers the merge base already gives, except the three rows with prose
# beside one declaration: they are the correction of the ticket, and the only one.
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
    "a-head-in-brackets-behind-the-cell": (
        "LANE_RESULT outcome=done (head=f1e53fc)",
        "done",
        None,
    ),
    "a-count-in-brackets-behind-the-cell": (
        "LANE_RESULT outcome=done, 12 passed (failed=0)",
        "done",
        None,
    ),
    "a-lone-backtick-behind-the-cell": ("LANE_RESULT outcome=done `", "done", None),
    "an-empty-second-cell": ("LANE_RESULT outcome=done outcome=", "done", None),
    "prose-beside-withdrawn-citation": (
        "TERMINAL accepted (ledger row of the close). The lane is complete.\n"
        "LANE_RESULT outcome=withdrawn withdrawn-by=2026-12-30T19:17:48Z",
        "withdrawn",
        "2026-12-30T19:17:48Z",
    ),
}

# Three lines the decision reads otherwise than the closer did before OMN-28838: it looks past
# inline code, the closer never did. AC3 allows one change of an answer only, so the closer
# keeps its own reading of a line with an outcome cell. Per line: what the decision answers
# (reading, outcome, citation candidates), then what the closer answers.
DECISION_AND_CLOSER = {
    "quoted-outcome-example-only": (
        "TERMINAL `an example outcome=done inside a quote` stands here",
        (EnumDeclarationReading.NONE, None, ()),
        ("done", None),
    ),
    "quoted-only-citation-beside-withdrawn": (
        "LANE_RESULT outcome=withdrawn `a cited withdrawn-by=2026-12-30T19:17:48Z example`",
        (EnumDeclarationReading.DECLARED, "withdrawn", ()),
        ("withdrawn", "2026-12-30T19:17:48Z"),
    ),
    "one-real-and-one-quoted-citation": (
        "LANE_RESULT outcome=withdrawn withdrawn-by=2026-12-30T19:17:48Z "
        "`and withdrawn-by=2026-12-31T09:00:00Z quoted`",
        (EnumDeclarationReading.DECLARED, "withdrawn", ("2026-12-30T19:17:48Z",)),
        ("withdrawn", None),
    ),
}

# Reports with prose that are not the one exception: the answer stays unknown as before.
PROSE_WITHOUT_EXACTLY_ONE_DECLARATION = {
    "two-equal-rows": f"{PROSE_BESIDE_ONE_DECLARATION}\nLANE_RESULT outcome=done",
    "a-row-and-an-equal-json-line": f'{PROSE_BESIDE_ONE_DECLARATION}\n{{"outcome": "done"}}',
    "prose-alone": "TERMINAL accepted (ledger row of the close). The lane is complete.",
    "a-cell-behind-code": "LANE_RESULT `x`outcome=done",
    "a-cell-behind-code-beside-prose": (
        "LANE_RESULT `x`outcome=done\nTERMINAL row is queued for the host."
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


@pytest.mark.parametrize("name", sorted(DECISION_AND_CLOSER))
def test_a_line_with_a_cell_keeps_the_answer_of_the_closer(name: str) -> None:
    line, decided, closed = DECISION_AND_CLOSER[name]
    answer = DECLARATION_LINE.handle(
        ModelLaneDeclarationLineComputeRequest(
            line=line, markers=DECLARATION_MARKERS, outcome_vocabulary=LANE_OUTCOMES
        )
    ).read_declaration
    assert (answer.reading, answer.outcome, answer.citation_candidates) == decided
    assert (final_lane_outcome(line), final_lane_withdrawn_by(line)) == closed


@pytest.mark.parametrize("name", sorted(PROSE_WITHOUT_EXACTLY_ONE_DECLARATION))
def test_prose_without_exactly_one_declaration_changes_nothing(name: str) -> None:
    assert final_lane_outcome(PROSE_WITHOUT_EXACTLY_ONE_DECLARATION[name]) == "unknown"
