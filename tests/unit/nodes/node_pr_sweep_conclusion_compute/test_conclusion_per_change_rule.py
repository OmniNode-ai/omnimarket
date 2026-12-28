# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""When may the sweep say that a change was merged: one row per clause (OMN-28672).

The expected answers are written by hand. Repository names and numbers are invented.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

REPO = "acme-test/widget"
OTHER_REPO = "acme-test/gadget"
TARGET = "trunk"
AT = "2030-01-02T03:04:05Z"

pytestmark = pytest.mark.unit


def _types() -> Any:
    return importlib.import_module("omnimarket.models.model_pr_sweep_conclusion")


def _node(leaf: str) -> Any:
    return importlib.import_module(
        f"omnimarket.nodes.node_pr_sweep_conclusion_compute.{leaf}"
    )


def candidate(number: int = 7, repo: str = REPO) -> Any:
    return _types().ModelPrChangeRef(repo=repo, pr_number=number)


def outcome(
    number: int = 7,
    repo: str = REPO,
    action: str = "enqueued",
    target: str | None = TARGET,
    node_id: str | None = "N7",
) -> Any:
    return _types().ModelPrMergeOutcome(
        repo=repo,
        pr_number=number,
        target_branch=target,
        action=action,
        node_id=node_id,
    )


def read(
    node_id: str = "N7",
    number: int | None = 7,
    repo: str | None = REPO,
    target: str | None = TARGET,
    state: str | None = "MERGED",
    merged_at: str | None = AT,
) -> Any:
    return _types().ModelPrMergedRead(
        node_id=node_id,
        repo=repo,
        pr_number=number,
        target_branch=target,
        state=state,
        merged_at=merged_at,
    )


def decide(
    candidates: list[Any],
    outcomes: list[Any],
    reads: list[Any],
    is_preview: bool = False,
) -> list[tuple[str, int, bool, str | None]]:
    models = _node("models.model_pr_sweep_conclusion")
    handler = _node("handlers.handler_pr_sweep_conclusion").HandlerPrSweepConclusion()
    result = handler.handle(
        models.ModelPrSweepConclusionRequest(
            candidates=tuple(candidates),
            outcomes=tuple(outcomes),
            reads=tuple(reads),
            is_preview=is_preview,
        )
    )
    return [
        (
            c.repo,
            c.pr_number,
            c.confirmed,
            None if c.reason is None else c.reason.value,
        )
        for c in result.conclusions
    ]


def one(
    outcomes: list[Any], reads: list[Any], is_preview: bool = False
) -> tuple[bool, str | None]:
    answers = decide([candidate()], outcomes, reads, is_preview)
    assert [(a[0], a[1]) for a in answers] == [(REPO, 7)]
    return answers[0][2], answers[0][3]


@pytest.mark.parametrize(
    "action", ["merged_now", "enqueued", "already_queued", "auto_merge_armed"]
)
def test_each_result_that_may_have_merged_is_confirmed_by_a_merged_read(
    action: str,
) -> None:
    assert one([outcome(action=action)], [read()]) == (True, None)


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("preview", "preview"),
        ("held", "held"),
        ("capped", "capped"),
        ("disarmed", "disarmed"),
        ("failed", "failed"),
        ("raised", "failed"),
    ],
)
def test_every_other_result_stands_whatever_the_read_says(
    action: str, reason: str
) -> None:
    assert one([outcome(action=action)], [read()]) == (False, reason)


def test_preview_concludes_nothing() -> None:
    assert one([outcome()], [read()], is_preview=True) == (False, "preview")


@pytest.mark.parametrize(
    "merged_at",
    [AT, "2030-01-02T03:04:05+00:00", "2030-01-02T03:04:05.250-04:00"],
)
def test_a_time_with_a_zone_counts(merged_at: str) -> None:
    assert one([outcome()], [read(merged_at=merged_at)]) == (True, None)


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"state": "OPEN", "merged_at": None}, "queued"),
        ({"state": "CLOSED", "merged_at": None}, "closed_unmerged"),
        ({"state": "MERGED", "merged_at": None}, "unread"),
        ({"state": "MERGED", "merged_at": ""}, "unread"),
        ({"state": "MERGED", "merged_at": "soon"}, "unread"),
        ({"state": "MERGED", "merged_at": "2030-01-02T03:04:05"}, "unread"),
        ({"state": "OPEN", "merged_at": AT}, "unread"),
        ({"state": "CLOSED", "merged_at": AT}, "unread"),
        ({"state": None, "merged_at": AT}, "unread"),
        ({"state": "DRAFT", "merged_at": None}, "unread"),
        ({"repo": OTHER_REPO}, "unread"),
        ({"repo": None}, "unread"),
        ({"number": 8}, "unread"),
        ({"number": None}, "unread"),
        ({"target": None}, "unread"),
        ({"node_id": "N8"}, "unread"),
        ({"target": "release"}, "other_target"),
    ],
)
def test_a_read_that_does_not_say_merged_for_this_change(
    kwargs: dict[str, Any], reason: str
) -> None:
    assert one([outcome()], [read(**kwargs)]) == (False, reason)


def test_no_read_at_all_is_unread() -> None:
    assert one([outcome()], []) == (False, "unread")


def test_two_reads_of_one_node_id_are_unread() -> None:
    assert one([outcome()], [read(), read()]) == (False, "unread")


def test_an_outcome_without_node_id_is_unread() -> None:
    assert one([outcome(node_id=None)], [read()]) == (False, "unread")


@pytest.mark.parametrize("target", [None, ""])
def test_an_unknown_expected_target_confirms_nothing(target: str | None) -> None:
    assert one([outcome(target=target)], [read()]) == (False, "target_missing")


def test_a_missing_outcome_confirms_nothing() -> None:
    confirmed, reason = one([], [read()])
    assert confirmed is False
    assert reason is not None


def test_a_doubled_outcome_confirms_nothing() -> None:
    confirmed, reason = one([outcome(), outcome()], [read()])
    assert confirmed is False
    assert reason is not None


def test_a_whole_round_answers_each_candidate_by_itself_in_order() -> None:
    numbers = [1, 2, 3, 4]
    outcomes = [
        outcome(1, node_id="N1"),
        outcome(2, node_id="N2", action="held"),
        outcome(3, node_id="N3", action="already_queued"),
        outcome(4, node_id="N4"),
    ]
    reads = [
        read("N4", 4, state="CLOSED", merged_at=None),
        read("N3", 3, state="OPEN", merged_at=None),
        read("N2", 2),
        read("N1", 1),
    ]
    assert decide([candidate(n) for n in numbers], outcomes, reads) == [
        (REPO, 1, True, None),
        (REPO, 2, False, "held"),
        (REPO, 3, False, "queued"),
        (REPO, 4, False, "closed_unmerged"),
    ]


def test_order_of_outcomes_and_reads_does_not_matter() -> None:
    outcomes = [outcome(2, node_id="N2"), outcome(1, node_id="N1")]
    reads = [read("N1", 1), read("N2", 2, state="OPEN", merged_at=None)]
    assert decide([candidate(1), candidate(2)], outcomes, reads) == [
        (REPO, 1, True, None),
        (REPO, 2, False, "queued"),
    ]


def test_the_same_number_in_another_repository_is_another_change() -> None:
    outcomes = [
        outcome(node_id="W7"),
        outcome(repo=OTHER_REPO, node_id="G7", action="failed"),
    ]
    reads = [read("W7"), read("G7", repo=OTHER_REPO)]
    assert decide([candidate(), candidate(repo=OTHER_REPO)], outcomes, reads) == [
        (REPO, 7, True, None),
        (OTHER_REPO, 7, False, "failed"),
    ]


def test_conclude_answers_one_candidate_from_the_whole_round() -> None:
    conclude = _node("handlers.handler_pr_sweep_conclusion").conclude
    answer = conclude(
        candidate(),
        (outcome(1, node_id="N1"), outcome()),
        (read("N1", 1), read()),
        False,
    )
    assert (answer.repo, answer.pr_number, answer.confirmed) == (REPO, 7, True)
