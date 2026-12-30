# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reducer judge refuses what the file judge refuses (OMN-19609, L10).

Measured 2026-12-05: the last 2,000 rows of the ledger file were judged identically by both judges, but a
command built for each of the file judge's state guards was not. A second RULING on a subject that carries
an unacknowledged one and a TERMINAL that asserts friction with no FRICTION row were refused by the file
judge and accepted by the reducer. The judge that writes to the database alone must refuse both, under
the same rule names, before the serve can stop calling the file judge.

Each command below is refused by the file judge's guard of the same ticket; the control beside it (the
same row made legal) is accepted, so a guard that refuses everything fails too.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_judge import (
    JudgeHistory,
    judge_row,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.models.model_work_ledger_judge import (
    EnumJudgeVerdict,
)

pytestmark = pytest.mark.unit

LEDGER = next(iter(GOVERNED_LEDGER_NAMES))

RULING = '{stamp} | RULING | lane=orch-a | ticket=OMN-990001 | question=which way? | "go left"'
FIRST_RULING = RULING.format(stamp="2026-12-05T21:59:00Z")
SECOND_RULING = RULING.format(stamp="2026-12-05T22:00:10Z")
TERMINAL_WITH_FRICTION = (
    "2026-12-05T22:00:10Z | TERMINAL | lane=lane-f | ticket=OMN-990002 | outcome=blocked | "
    "friction=the lab was down | delegated=0 delegation_reason=not-attempted:blocked"
)
FRICTION_ROW = "2026-12-05T21:00:00Z | FRICTION | lane=lane-f | ticket=OMN-990002 | cost=~1 lane-hours | lab down"
FRICTION_WITHOUT_COST = "2026-12-05T22:00:10Z | FRICTION | lane=lane-f | ticket=OMN-990002 | the lab was down"
QUESTION = (
    "{stamp} | MSG | from=lane-q | to=operator | id={stamp}-lane-q | qkey=repo#782 | "
    "may this pull request merge?"
)
FIRST_QUESTION = QUESTION.format(stamp="2026-12-05T21:00:00Z")
SECOND_QUESTION = QUESTION.format(stamp="2026-12-05T22:00:10Z")
RELEASE_CITING = (
    "2026-12-05T22:00:10Z | RELEASE | lane=lane-r | re=2026-12-05T20:00:00Z-lane-r | "
    "ruling=2026-12-05T21:11:11Z | lifted"
)
RULING_AT_CITED_STAMP = (
    '2026-12-05T21:11:11Z | RULING | lane=orch-a | question=lift it? | "yes, lift it"'
)
CLAIM_WITH_DISPOSITION = (
    "2026-12-05T21:00:00Z | CLAIM | lane=lane-w | ticket=OMN-990004 | "
    "worktree=kept:omni_worktrees/OMN-990004/omnimarket:removal-not-authorized | building"
)
TERMINAL_KEEPING_IT = (
    "2026-12-05T22:00:10Z | TERMINAL | lane=lane-w | ticket=OMN-990004 | outcome=blocked | "
    "friction=none | delegated=0 delegation_reason=not-attempted:blocked | "
    "worktree=kept:omni_worktrees/OMN-990004/omnimarket:removal-not-authorized"
)


def _rule(row: str, existing: str, history: JudgeHistory | None = None) -> str | None:
    verdict = judge_row(row, existing, LEDGER, history=history)
    if verdict.verdict is EnumJudgeVerdict.ACCEPT:
        return None
    assert verdict.rule is not None
    return verdict.rule


class _History:
    """The history the database answers beyond the trailing window the judge is handed."""

    def __init__(
        self,
        *,
        friction_lanes: frozenset[str] = frozenset(),
        ruling_stamps: frozenset[str] = frozenset(),
        question_rows: str = "",
    ) -> None:
        self._friction_lanes = friction_lanes
        self._ruling_stamps = ruling_stamps
        self._question_rows = question_rows

    def has_friction_row(self, lane: str) -> bool:
        return lane in self._friction_lanes

    def ruling_stamps(self) -> frozenset[str]:
        return self._ruling_stamps

    def question_rows(self) -> str:
        return self._question_rows


def test_a_second_ruling_on_an_unacknowledged_subject_is_refused_as_the_file_judge_does() -> (
    None
):
    assert _rule(SECOND_RULING, FIRST_RULING + "\n") == (
        "OMN-18258 ruling guard rejected append"
    )


def test_a_ruling_that_amends_the_standing_one_is_accepted() -> None:
    amended = SECOND_RULING + " | amends=2026-12-05T21:59:00Z"
    assert _rule(amended, FIRST_RULING + "\n") is None


def test_a_terminal_asserting_friction_with_no_friction_row_is_refused() -> None:
    assert _rule(TERMINAL_WITH_FRICTION, "") == (
        f"OMN-18274 friction guard rejected append to {LEDGER}"
    )


def test_a_terminal_whose_friction_row_is_on_the_ledger_is_accepted() -> None:
    assert _rule(TERMINAL_WITH_FRICTION, FRICTION_ROW + "\n") is None


def test_a_friction_row_older_than_the_window_is_found_through_the_history() -> None:
    history = _History(friction_lanes=frozenset({"lane-f"}))
    assert _rule(TERMINAL_WITH_FRICTION, "", history) is None


def test_a_friction_row_without_a_cost_is_refused() -> None:
    assert _rule(FRICTION_WITHOUT_COST, "") == (
        f"OMN-18274 friction guard rejected append to {LEDGER}"
    )


def test_an_operator_question_still_open_is_refused_when_asked_again() -> None:
    assert _rule(SECOND_QUESTION, FIRST_QUESTION + "\n") == (
        f"OMN-20891 operator question rejected append to {LEDGER}"
    )


def test_an_open_question_older_than_the_window_is_found_through_the_history() -> None:
    history = _History(question_rows=FIRST_QUESTION + "\n")
    assert _rule(SECOND_QUESTION, "", history) == (
        f"OMN-20891 operator question rejected append to {LEDGER}"
    )


def test_the_first_time_a_question_is_asked_it_is_accepted() -> None:
    assert _rule(FIRST_QUESTION, "") is None


def test_a_release_citing_no_ruling_row_is_refused() -> None:
    assert _rule(RELEASE_CITING, "") == (
        f"OMN-22478 ruling citation rejected append to {LEDGER}"
    )


def test_a_release_citing_a_ruling_row_is_accepted() -> None:
    assert _rule(RELEASE_CITING, RULING_AT_CITED_STAMP + "\n") is None
    history = _History(ruling_stamps=frozenset({"2026-12-05T21:11:11Z"}))
    assert _rule(RELEASE_CITING, "", history) is None


def test_a_claim_spelling_its_worktree_as_a_disposition_can_be_closed() -> None:
    """OMN-22196: the claimed path is read through its disposition, as the file judge reads it."""
    assert _rule(TERMINAL_KEEPING_IT, CLAIM_WITH_DISPOSITION + "\n") is None
