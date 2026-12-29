# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A draft a second lane accepted at its head gets its next step from the landing decision (OMN-27838 AC9).

The steps are the join of the base, the whole test run and the Lab line, one at a time. Nothing here marks a change
ready or merges it, and each clause that withholds a step is held by a fact of its own: no acceptance, an acceptance
of another head, a hold, a step already running, and a read that was not made.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingDraftStep,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
    ModelLandingPolicy,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 29, 7, 0, 0, tzinfo=UTC)
HEAD = "12e5044971c3cf2dd1160b14c35bd0d63c920578"
OLD_HEAD = "9d078605085efa11174d663730f3b8311e42efce"
REPO = "OmniNode-ai/omnimarket"
PR = f"{REPO}#7001"


def _row(**over: Any) -> dict[str, Any]:
    """An accepted draft whose reads are all made and whose base is joined."""
    row: dict[str, Any] = {
        "pr": PR,
        "head_sha": HEAD,
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "created_at": "2026-12-29T06:00:00Z",
        "suspensions": ["draft"],
        "reading_accepted_head": HEAD,
        "whole_tests": {"head_sha": HEAD, "state": "not_run"},
        "lab_line": {"named_head": None},
    }
    row.update(over)
    return row


def _decide(
    *,
    state: dict[str, Any] | None = None,
    at: datetime = NOW,
    facts: dict[str, Any] | None = None,
    **over: Any,
) -> ModelLandingDecision:
    body: dict[str, Any] = {
        "tick": 5,
        "observed_at": at.isoformat(),
        "prs": [_row(**over)],
        "state": state or {"last_tick": 4, "records": []},
    }
    body.update(facts or {})
    return decide_landing(ModelLandingFacts.model_validate(body))


def _steps(decision: ModelLandingDecision) -> list[tuple[str, str, str]]:
    return [(s.pr, s.head_sha, s.step.value) for s in decision.draft_steps]


def _again(
    first: ModelLandingDecision, *, after: timedelta, **over: Any
) -> ModelLandingDecision:
    """The next tick, fed the state the first one returned."""
    return _decide(
        state=first.next_state.model_dump(mode="json"),
        at=NOW + after,
        facts={"tick": 6},
        **over,
    )


@pytest.mark.parametrize(
    ("over", "step"),
    [
        ({"lacks_base_head": True}, EnumLandingDraftStep.JOIN_BASE),
        ({"merge_state": "behind"}, EnumLandingDraftStep.JOIN_BASE),
        ({"merge_state": "conflicting"}, EnumLandingDraftStep.JOIN_BASE),
        ({}, EnumLandingDraftStep.WHOLE_TESTS),
        (
            {"whole_tests": {"head_sha": OLD_HEAD, "state": "passed"}},
            EnumLandingDraftStep.WHOLE_TESTS,
        ),
        (
            {"whole_tests": {"head_sha": HEAD, "state": "passed"}},
            EnumLandingDraftStep.LAB_LINE,
        ),
        (
            {
                "whole_tests": {"head_sha": HEAD, "state": "passed"},
                "lab_line": {"named_head": OLD_HEAD},
            },
            EnumLandingDraftStep.LAB_LINE,
        ),
    ],
)
def test_one_step_is_planned_in_order(
    over: dict[str, Any], step: EnumLandingDraftStep
) -> None:
    assert _steps(_decide(**over)) == [(PR, HEAD, step.value)]


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"lacks_base_head": True},
        {"merge_state": "conflicting"},
        {"whole_tests": {"head_sha": HEAD, "state": "passed"}},
        {
            "whole_tests": {"head_sha": HEAD, "state": "passed"},
            "lab_line": {"named_head": HEAD},
        },
    ],
)
def test_a_draft_is_never_merged_or_marked_ready(over: dict[str, Any]) -> None:
    decision = _decide(**over)
    assert {a.kind for a in decision.actions} <= {EnumLandingActionKind.UPDATE_BRANCH}
    assert not decision.observed_actions


def test_a_behind_head_is_joined_through_the_branch_update_and_a_conflict_is_not() -> (
    None
):
    behind = _decide(lacks_base_head=True)
    assert [(a.kind, a.subject, a.head_sha) for a in behind.actions] == [
        (EnumLandingActionKind.UPDATE_BRANCH, PR, HEAD)
    ]
    conflicting = _decide(merge_state="conflicting")
    assert not conflicting.actions


def test_a_lab_line_at_the_head_leaves_nothing_to_plan() -> None:
    done = _decide(
        whole_tests={"head_sha": HEAD, "state": "passed"},
        lab_line={"named_head": HEAD},
        lacks_base_head=True,
    )
    assert not done.draft_steps
    assert not done.actions


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({"reading_accepted_head": None}, id="not-accepted"),
        pytest.param({"reading_accepted_head": OLD_HEAD}, id="old-head"),
        pytest.param({"suspensions": ["draft", "hold"]}, id="held"),
        pytest.param({"suspensions": ["draft", "do_not_land"]}, id="do-not-land"),
        pytest.param({"suspensions": ["draft", "owned"]}, id="a-lane-holds-it"),
        pytest.param({"collaborator": True}, id="collaborator"),
        pytest.param(
            {"parents": [f"{REPO}#7000"], "open_parents": [f"{REPO}#7000"]},
            id="open-parent",
        ),
        pytest.param(
            {"whole_tests": {"head_sha": HEAD, "state": "running"}},
            id="test-run-running",
        ),
        pytest.param(
            {"whole_tests": {"head_sha": HEAD, "state": "failed"}},
            id="test-run-failed",
        ),
        pytest.param({"whole_tests": None}, id="test-runs-unread"),
        pytest.param({"lab_line": None}, id="lab-line-unread"),
    ],
)
def test_no_step_is_planned(over: dict[str, Any]) -> None:
    decision = _decide(**over)
    assert not decision.draft_steps
    assert not decision.actions


def test_a_change_that_is_no_draft_keeps_the_ordinary_rules() -> None:
    assert not _decide(suspensions=[]).draft_steps


def test_a_running_test_run_holds_the_join_too() -> None:
    decision = _decide(
        lacks_base_head=True, whole_tests={"head_sha": HEAD, "state": "running"}
    )
    assert not decision.draft_steps
    assert not decision.actions


def test_a_fixer_hold_holds_the_step_and_a_release_of_the_change_lifts_it() -> None:
    held = _decide(facts={"fixer_hold": [REPO]})
    assert not held.draft_steps
    released = _decide(
        facts={"fixer_hold": [REPO], "fixer_hold_released_prs": [PR]},
    )
    assert _steps(released) == [(PR, HEAD, "whole_tests")]


def test_a_repository_that_is_draining_gets_no_step() -> None:
    assert not _decide(facts={"drain_requested": [REPO]}).draft_steps


def test_a_planned_step_is_not_planned_twice_while_it_may_be_running() -> None:
    first = _decide()
    wait = timedelta(seconds=ModelLandingPolicy().lease_seconds)
    assert not _again(first, after=wait - timedelta(seconds=1)).draft_steps
    assert _steps(_again(first, after=wait + timedelta(seconds=1))) == [
        (PR, HEAD, "whole_tests")
    ]


def test_an_outstanding_step_holds_every_other_step_of_that_head() -> None:
    first = _decide()
    moved_base = _again(first, after=timedelta(minutes=5), lacks_base_head=True)
    assert not moved_base.draft_steps
    assert not moved_base.actions


def test_a_step_that_is_done_is_followed_by_the_next_at_once() -> None:
    first = _decide()
    then = _again(
        first,
        after=timedelta(minutes=5),
        whole_tests={"head_sha": HEAD, "state": "passed"},
    )
    assert _steps(then) == [(PR, HEAD, "lab_line")]


def test_a_new_head_is_not_held_by_the_old_head_step() -> None:
    first = _decide(lacks_base_head=True)
    moved = _again(
        first,
        after=timedelta(minutes=5),
        head_sha=OLD_HEAD,
        reading_accepted_head=OLD_HEAD,
    )
    assert _steps(moved) == [(PR, OLD_HEAD, "whole_tests")]


@pytest.mark.parametrize(
    "over",
    [{}, {"whole_tests": {"head_sha": HEAD, "state": "passed"}}],
)
def test_only_the_join_step_updates_the_branch(over: dict[str, Any]) -> None:
    decision = _decide(**over)
    assert decision.draft_steps
    assert not decision.actions


def test_a_planned_join_is_not_done_until_the_head_moves() -> None:
    first = _decide(lacks_base_head=True)
    again = _again(first, after=timedelta(minutes=5), lacks_base_head=True)
    assert not again.draft_steps
    assert not again.actions


def test_an_old_heads_passed_run_does_not_finish_the_planned_run() -> None:
    first = _decide()
    again = _again(
        first,
        after=timedelta(minutes=5),
        whole_tests={"head_sha": OLD_HEAD, "state": "passed"},
    )
    assert not again.draft_steps


def test_a_failed_run_ends_the_run_step_and_lets_the_conflict_join_follow() -> None:
    first = _decide()
    then = _again(
        first,
        after=timedelta(minutes=5),
        whole_tests={"head_sha": HEAD, "state": "failed"},
        merge_state="conflicting",
    )
    assert _steps(then) == [(PR, HEAD, "join_base")]


def test_a_posted_lab_line_ends_the_line_step_and_lets_the_conflict_join_follow() -> (
    None
):
    passed = {"head_sha": HEAD, "state": "passed"}
    first = _decide(whole_tests=passed)
    then = _again(
        first,
        after=timedelta(minutes=5),
        whole_tests=passed,
        lab_line={"named_head": HEAD},
        merge_state="conflicting",
    )
    assert _steps(then) == [(PR, HEAD, "join_base")]


def test_a_change_under_a_live_lease_gets_no_step() -> None:
    lease = {
        "pr": PR,
        "lease_id": 1,
        "brief_class": "real_red",
        "engine": "codex_high",
        "dispatched_at": "2026-12-29T06:59:00Z",
        "deadline_at": "2026-12-29T09:00:00Z",
        "dispatch_head": HEAD,
        "seen_heads": [HEAD],
        "last_seen_head": HEAD,
    }
    assert not _decide(
        state={"last_tick": 4, "records": [], "leases": [lease], "next_lease_id": 2}
    ).draft_steps


def test_a_repository_draining_beside_a_live_lease_gets_no_step() -> None:
    lease = {
        "pr": f"{REPO}#7002",
        "lease_id": 1,
        "brief_class": "real_red",
        "engine": "codex_high",
        "dispatched_at": "2026-12-29T06:59:00Z",
        "deadline_at": "2026-12-29T09:00:00Z",
        "dispatch_head": HEAD,
        "seen_heads": [HEAD],
        "last_seen_head": HEAD,
    }
    decision = _decide(
        state={"last_tick": 4, "records": [], "leases": [lease], "next_lease_id": 2},
        facts={"drain_requested": [REPO]},
    )
    assert not decision.draft_steps


def test_an_observe_only_repository_gets_no_step() -> None:
    decision = _decide(
        state={"last_tick": 4, "records": [], "observe_only_repos": [REPO]}
    )
    assert not decision.draft_steps
