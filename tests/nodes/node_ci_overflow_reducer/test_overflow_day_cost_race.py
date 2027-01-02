# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Day-cost race: two decisions made before any run is counted. Test values only."""

from __future__ import annotations

from typing import Any

import pytest

from tests.nodes.node_ci_overflow_reducer.support import (
    N,
    ask,
    decided,
    decision,
    only,
    record,
    state,
)

pytestmark = pytest.mark.unit


def _state_of(result: Any) -> Any:
    return getattr(result, "state", result)


def _run_two(cost_allows_runs: int | None, day_limit: int) -> tuple[Any, Any]:
    first_q = ask("q1", run=100)
    second_q = ask("q2", run=101)
    before = state(record("asked", first_q), record("asked", second_q))

    def event(question: Any) -> Any:
        what = decision(question).model_copy(
            update={"cost_allows_runs": cost_allows_runs, "day_limit": day_limit}
        )
        return decided(question, what=what, day_limit=day_limit)

    after_first = _state_of(N.reduce(before, event(first_q)))
    after_second = _state_of(N.reduce(after_first, event(second_q)))
    return after_first, after_second


def test_overflow_day_cost_race_second_decision_stays_on_day_cost() -> None:
    after_first, after_second = _run_two(1, 5)
    assert only(after_first.records, ask("q1", run=100)).phase.value == "reserved"
    second = only(after_second.records, ask("q2", run=101))
    assert (second.phase.value, second.reason.value) == ("stayed", "day_cost")
    assert after_second.today.runs == 1


def test_overflow_day_cost_race_two_runs_allowed_by_cost() -> None:
    _, after_second = _run_two(2, 5)
    assert only(after_second.records, ask("q1", run=100)).phase.value == "reserved"
    assert only(after_second.records, ask("q2", run=101)).phase.value == "reserved"


def test_overflow_day_cost_race_no_cost_answer_reserves_both() -> None:
    _, after_second = _run_two(None, 5)
    assert only(after_second.records, ask("q1", run=100)).phase.value == "reserved"
    assert only(after_second.records, ask("q2", run=101)).phase.value == "reserved"


def test_overflow_day_cost_race_day_limit_judged_before_day_cost() -> None:
    _, after_second = _run_two(1, 1)
    second = only(after_second.records, ask("q2", run=101))
    assert (second.phase.value, second.reason.value) == ("stayed", "day_limit")


def test_overflow_day_cost_race_zero_cost_allows_stays_first() -> None:
    after_first, _ = _run_two(0, 5)
    first = only(after_first.records, ask("q1", run=100))
    assert (first.phase.value, first.reason.value) == ("stayed", "day_cost")
