# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Acceptance cases of the closer run verdict (OMN-28381 AC1 and AC2).

Every expected answer is worked out from the ticket's written rule and from the counts of the
recorded runs; none comes from a model. Ticket ids and error texts are made up.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import NamedTuple

import pytest
import yaml

from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_closer_run_verdict_compute.models.model_closer_run_verdict import (
    ModelCloserRunVerdictRequest,
    ModelCloserRunVerdictResult,
)

pytestmark = pytest.mark.unit

Decision = Callable[[ModelCloserRunVerdictRequest], ModelCloserRunVerdictResult]

TWELVE = [f"T-{n}" for n in range(1, 13)]
SAME = "ticket read failed"


class Case(NamedTuple):
    listed: list[str]
    errors: dict[str, str]
    not_reached: list[str]
    verdict: str
    reason: str
    checked: int
    errored: int
    unreached: int
    common_error: str | None


def _all_errored(common: str | None) -> Case:
    """A recorded run in which each of the twelve tickets ended with an error."""
    errors = {i: common if common else f"error reading {i}" for i in TWELVE}
    return Case(TWELVE, errors, [], "failed", "none_checked", 0, 12, 0, common)


# The six recorded runs of the older sweep, by the time each started. The record says the
# last three failed runs had one cause each; for the first two it says nothing about that,
# so their made-up texts differ and no common error is expected.
RECORDED = {
    "2026-12-10T21:45Z": _all_errored(None),
    "2026-12-13T09:45Z": _all_errored(None),
    "2026-12-16T19:45Z": _all_errored(SAME),
    "2026-12-17T05:46Z": _all_errored(SAME),
    "2026-12-17T11:45Z": _all_errored(SAME),
    "2026-12-08T19:45Z": Case(
        TWELVE, {}, TWELVE[3:], "degraded", "not_all_reached", 3, 0, 9, None
    ),
}

BY_HAND = {
    "nothing_listed": Case([], {}, [], "completed", "nothing_listed", 0, 0, 0, None),
    "nothing_listed_ignores_other_ids": Case(
        [], {"X": SAME}, ["Y"], "completed", "nothing_listed", 0, 0, 0, None
    ),
    "all_checked": Case(["A", "B"], {}, [], "completed", "all_checked", 2, 0, 0, None),
    "one_listed_and_errored": Case(
        ["A"], {"A": SAME}, [], "failed", "none_checked", 0, 1, 0, None
    ),
    "one_checked_among_eleven_errors": Case(
        TWELVE,
        dict.fromkeys(TWELVE[1:], SAME),
        [],
        "degraded",
        "some_errored",
        1,
        11,
        0,
        SAME,
    ),
    "one_error_of_two": Case(
        ["A", "B"], {"A": SAME}, [], "degraded", "some_errored", 1, 1, 0, None
    ),
    "two_errors_that_differ": Case(
        ["A", "B", "C"],
        {"A": "first", "B": "second"},
        [],
        "degraded",
        "some_errored",
        1,
        2,
        0,
        None,
    ),
    "errored_and_not_reached": Case(
        ["A", "B", "C"],
        {"A": SAME},
        ["B"],
        "degraded",
        "some_errored",
        1,
        1,
        1,
        None,
    ),
    "one_not_reached": Case(
        ["A", "B"], {}, ["B"], "degraded", "not_all_reached", 1, 0, 1, None
    ),
    "none_reached": Case(
        ["A", "B"], {}, ["A", "B"], "failed", "none_checked", 0, 0, 2, None
    ),
    "none_checked_by_errors_and_unreached": Case(
        ["A", "B", "C"],
        {"A": SAME, "B": SAME},
        ["C"],
        "failed",
        "none_checked",
        0,
        2,
        1,
        SAME,
    ),
    "id_in_errors_and_not_reached": Case(
        ["A", "B", "C"],
        {"A": SAME, "B": SAME},
        ["B"],
        "degraded",
        "some_errored",
        1,
        1,
        1,
        None,
    ),
    "id_listed_twice": Case(
        ["A", "A", "B"], {"A": SAME}, [], "degraded", "some_errored", 1, 1, 0, None
    ),
    "not_reached_id_listed_twice": Case(
        ["A", "B", "B"], {}, ["B", "B"], "degraded", "not_all_reached", 1, 0, 1, None
    ),
    "unlisted_ids_ignored": Case(
        ["A"], {"X": SAME}, ["Y"], "completed", "all_checked", 1, 0, 0, None
    ),
}

ALL_CASES = {**RECORDED, **BY_HAND}


def _request(case: Case) -> ModelCloserRunVerdictRequest:
    return ModelCloserRunVerdictRequest(
        listed=case.listed, errors=case.errors, not_reached=case.not_reached
    )


def _expected(case: Case) -> dict[str, object]:
    return {
        "verdict": case.verdict,
        "reason": case.reason,
        "checked": case.checked,
        "errored": case.errored,
        "unreached": case.unreached,
        "common_error": case.common_error,
    }


def _wrong_cases(decision: Decision) -> list[str]:
    return [
        name
        for name, case in ALL_CASES.items()
        if decision(_request(case)).model_dump() != _expected(case)
    ]


def _node(request: ModelCloserRunVerdictRequest) -> ModelCloserRunVerdictResult:
    return CloserRunVerdict().handle(request)


@pytest.mark.parametrize("name", list(RECORDED))
def test_recorded_run(name: str) -> None:
    case = RECORDED[name]
    assert _node(_request(case)).model_dump() == _expected(case)


@pytest.mark.parametrize("name", list(BY_HAND))
def test_rule_case(name: str) -> None:
    case = BY_HAND[name]
    assert _node(_request(case)).model_dump() == _expected(case)


def _always_completed(
    request: ModelCloserRunVerdictRequest,
) -> ModelCloserRunVerdictResult:
    return _node(request).model_copy(update={"verdict": "completed"})


def _error_counted_as_checked(
    request: ModelCloserRunVerdictRequest,
) -> ModelCloserRunVerdictResult:
    return _node(request.model_copy(update={"errors": {}}))


def _not_reached_ignored(
    request: ModelCloserRunVerdictRequest,
) -> ModelCloserRunVerdictResult:
    return _node(request.model_copy(update={"not_reached": []}))


def _failed_for_one_error(
    request: ModelCloserRunVerdictRequest,
) -> ModelCloserRunVerdictResult:
    result = _node(request)
    if result.errored:
        return result.model_copy(update={"verdict": "failed"})
    return result


PLANTED = {
    "always_completed": _always_completed,
    "error_counted_as_checked": _error_counted_as_checked,
    "not_reached_ignored": _not_reached_ignored,
    "failed_for_one_error": _failed_for_one_error,
}


@pytest.mark.parametrize("name", list(PLANTED))
def test_planted_wrong_decision_is_refused(name: str) -> None:
    assert _wrong_cases(PLANTED[name])


def test_the_answer_goes_out_on_the_declared_topic() -> None:
    package = files("omnimarket.nodes.node_closer_run_verdict_compute")
    contract = yaml.safe_load((package / "contract.yaml").read_text(encoding="utf-8"))
    topic = "onex.evt.omnimarket.closer-run-verdict-completed.v1"
    assert contract["terminal_event"] == topic
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.closer-run-verdict-completed.v1"
    ]
