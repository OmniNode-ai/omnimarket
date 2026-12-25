# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Whether a job goes on or stops, judged from the failed checks of each round.

The expected answers are the written rule and four recorded jobs. No model says what is right.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_commit_round_verdict_compute.handlers.handler_commit_round_verdict import (
    CommitRoundVerdict,
)
from omnimarket.nodes.node_commit_round_verdict_compute.models.model_commit_round_verdict import (
    ModelCommitRoundVerdictRequest,
    ModelCommitRoundVerdictResult,
)

pytestmark = pytest.mark.unit

Decision = Callable[[ModelCommitRoundVerdictRequest], ModelCommitRoundVerdictResult]


@dataclass(frozen=True)
class Case:
    name: str
    rounds: list[list[str]]
    ceiling: int
    verdict: str
    at: list[str]
    reason: str


_RECORDED_CEILING = 10

# Failed checks of each round of four recorded jobs, and the answer after each round.
_RECORDED_JOBS: dict[str, list[tuple[list[str], str]]] = {
    "job_one": [
        (["test-duration-record-check"], "go_on"),
        (["overlay-root-read-ratchet"], "go_on"),
        (["entry-point-format"], "go_on"),
    ],
    "job_two": [
        (["canonical-file-shape"], "go_on"),
        (["commit-hygiene", "no-id-from-stamp"], "go_on"),
        (["validate-spdx-headers"], "go_on"),
    ],
    "job_three": [
        (["canonical-file-shape", "check-hardcoded-model-config-compute"], "go_on"),
        (["public-repo-hygiene"], "go_on"),
        (["ledger-file-census-ratchet"], "go_on"),
    ],
    "job_four": [
        (["check-hardcoded-model-config-compute"], "go_on"),
        (["git-env-scrub"], "go_on"),
        (["git-env-scrub"], "stop"),
    ],
}


def _recorded_cases() -> list[Case]:
    cases: list[Case] = []
    for job, rounds in _RECORDED_JOBS.items():
        for count, (failed, verdict) in enumerate(rounds, start=1):
            stopped = verdict == "stop"
            cases.append(
                Case(
                    name=f"{job}_after_round_{count}",
                    rounds=[entry for entry, _ in rounds[:count]],
                    ceiling=_RECORDED_CEILING,
                    verdict=verdict,
                    at=sorted(failed) if stopped else [],
                    reason="same_place_twice" if stopped else "new_place",
                )
            )
    return cases


_RULE_CASES: list[Case] = [
    Case("rule_no_round", [], 3, "go_on", [], "no_round"),
    Case("rule_all_passed", [["a"], []], 10, "passed", [], "all_passed"),
    Case(
        "rule_same_place_twice",
        [["a", "b"], ["c", "b"]],
        10,
        "stop",
        ["b"],
        "same_place_twice",
    ),
    Case("rule_ceiling", [["a"], ["b"], ["d", "c"]], 3, "stop", ["c", "d"], "ceiling"),
    Case("rule_new_place", [["a"]], 10, "go_on", [], "new_place"),
    Case(
        "border_ceiling_reached_by_a_passing_round",
        [["a"], ["b"], []],
        3,
        "passed",
        [],
        "all_passed",
    ),
    Case(
        "border_same_place_twice_exactly_at_the_ceiling",
        [["a"], ["b"], ["b"]],
        3,
        "stop",
        ["b"],
        "same_place_twice",
    ),
    Case(
        "border_a_check_comes_back_after_one_round_without_it",
        [["a"], ["b"], ["a"]],
        10,
        "go_on",
        [],
        "new_place",
    ),
    Case("border_past_the_ceiling", [["a"], ["b"], ["c"]], 2, "stop", ["c"], "ceiling"),
    Case("border_ceiling_of_one", [["a"]], 1, "stop", ["a"], "ceiling"),
    Case(
        "a_name_listed_twice_counts_once_and_names_are_sorted",
        [["b", "a", "a"], ["a", "b", "b"]],
        10,
        "stop",
        ["a", "b"],
        "same_place_twice",
    ),
    Case(
        "a_name_listed_twice_counts_once_at_the_ceiling",
        [["x"], ["z", "y", "z"]],
        2,
        "stop",
        ["y", "z"],
        "ceiling",
    ),
]


def _request(case: Case) -> ModelCommitRoundVerdictRequest:
    return ModelCommitRoundVerdictRequest(rounds=case.rounds, ceiling=case.ceiling)


def _expected(case: Case) -> ModelCommitRoundVerdictResult:
    return ModelCommitRoundVerdictResult.model_validate(
        {"verdict": case.verdict, "at": case.at, "reason": case.reason}
    )


def _wrong_answers(decision: Decision) -> list[str]:
    """The names of the recorded and written cases the decision answers wrongly."""
    return [
        case.name
        for case in [*_recorded_cases(), *_RULE_CASES]
        if decision(_request(case)) != _expected(case)
    ]


def _node(request: ModelCommitRoundVerdictRequest) -> ModelCommitRoundVerdictResult:
    return CommitRoundVerdict().handle(request)


@pytest.mark.parametrize("case", _recorded_cases(), ids=lambda case: case.name)
def test_recorded_job_is_answered_after_every_round(case: Case) -> None:
    assert _node(_request(case)) == _expected(case)


@pytest.mark.parametrize("case", _RULE_CASES, ids=lambda case: case.name)
def test_written_rule(case: Case) -> None:
    assert _node(_request(case)) == _expected(case)


def test_written_rule_refuses_a_ceiling_below_one() -> None:
    with pytest.raises(ValidationError):
        ModelCommitRoundVerdictRequest(rounds=[], ceiling=0)


def _answer(
    verdict: str, reason: str, at: list[str] | None = None
) -> ModelCommitRoundVerdictResult:
    return ModelCommitRoundVerdictResult.model_validate(
        {"verdict": verdict, "at": at or [], "reason": reason}
    )


def _always_stops_at_the_third_round(
    request: ModelCommitRoundVerdictRequest,
) -> ModelCommitRoundVerdictResult:
    rounds = request.rounds
    if rounds and rounds[-1] and len(rounds) >= 3:
        return _answer("stop", "ceiling", sorted(set(rounds[-1])))
    return _node(request)


def _never_stops(
    request: ModelCommitRoundVerdictRequest,
) -> ModelCommitRoundVerdictResult:
    result = _node(request)
    return _answer("go_on", "new_place") if result.verdict == "stop" else result


def _stops_on_any_earlier_failure(
    request: ModelCommitRoundVerdictRequest,
) -> ModelCommitRoundVerdictResult:
    rounds = request.rounds
    if rounds and rounds[-1]:
        earlier = {name for entry in rounds[:-1] for name in entry}
        again = sorted(set(rounds[-1]) & earlier)
        if again:
            return _answer("stop", "same_place_twice", again)
    return _node(request)


def _ignores_the_ceiling(
    request: ModelCommitRoundVerdictRequest,
) -> ModelCommitRoundVerdictResult:
    return _node(request.model_copy(update={"ceiling": len(request.rounds) + 1}))


def _takes_the_ceiling_one_round_late(
    request: ModelCommitRoundVerdictRequest,
) -> ModelCommitRoundVerdictResult:
    return _node(request.model_copy(update={"ceiling": request.ceiling + 1}))


@pytest.mark.parametrize(
    "planted",
    [
        _always_stops_at_the_third_round,
        _never_stops,
        _stops_on_any_earlier_failure,
        _ignores_the_ceiling,
        _takes_the_ceiling_one_round_late,
    ],
)
def test_planted_wrong_decision_is_refused(planted: Decision) -> None:
    assert _wrong_answers(_node) == []
    assert _wrong_answers(planted)


def test_the_answer_goes_out_on_the_declared_topic() -> None:
    package = files("omnimarket.nodes.node_commit_round_verdict_compute")
    contract = yaml.safe_load((package / "contract.yaml").read_text(encoding="utf-8"))
    topic = "onex.evt.omnimarket.commit-round-verdict-decided.v1"
    assert contract["terminal_event"] == topic
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.commit-round-verdict-decided.v1"
    ]
