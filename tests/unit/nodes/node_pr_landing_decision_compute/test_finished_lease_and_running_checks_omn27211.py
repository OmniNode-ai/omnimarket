# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A finished lease does not carry a red head past the gate for running checks (OMN-27211).

The controller gathers a pull request's facts while its lease is still in the
state, and leaves its gate for running checks off a leased pull request. When
the decision releases that lease and a required check of the head has not
finished, it starts nothing on the head until the next tick, whose facts are
gathered without the lease and carry the gate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)

KEY = "OmniNode-ai/omnimarket#4101"
OTHER = "OmniNode-ai/omnimarket#4102"
THIRD = "OmniNode-ai/omnimarket#4103"
HEAD = "b29e034aa9964d93038556618a91a019ea127d8a"
OTHER_HEAD = "9e2a5a39f1c96212edbaee6e839b9ae85d31937a"
THIRD_HEAD = "1f2e3d4c5b6a79881726354453627180a9b8c7d6"
START = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
CHECK = "validator-tests (5/10)"
ANNOTATION = "AssertionError: expected the ratchet count to stay at its baseline"
OTHER_REQUIRED = "lint-group-1"
REQUIRED = [CHECK, OTHER_REQUIRED]
RUNNING = {"required_contexts": REQUIRED}
GATED = {"suspensions": ["gate"], "gate_reasons": ["pending_required"]}


def _pr(key: str = KEY, head: str = HEAD, **fields: Any) -> dict[str, Any]:
    return {
        "pr": key,
        "head_sha": head,
        "state": "open",
        "ci": "red",
        "red_class": "product",
        "red_checks": [CHECK],
        "merge_state": "blocked",
        "suspensions": [],
        "collaborator": False,
        "created_at": "2026-12-24T20:00:00Z",
        **RUNNING,
        **fields,
    }


def _tick(
    number: int,
    previous: ModelLandingDecision | None,
    *prs: dict[str, Any],
    ended: bool = False,
    result: str | None = None,
) -> ModelLandingDecision:
    """One tick. ``ended`` reports the process group of every held lease gone."""
    state = previous.next_state if previous else None
    leases = state.leases if state else ()
    return decide_landing(
        ModelLandingFacts.model_validate(
            {
                "tick": number,
                "observed_at": (START + timedelta(minutes=5 * number)).isoformat(),
                "prs": list(prs),
                "state": state.model_dump(mode="json")
                if state
                else {"last_tick": number - 1},
                "probes": [
                    {
                        "lease_id": lease.lease_id,
                        "group_alive": not ended,
                        "tagged_alive": False,
                    }
                    for lease in leases
                ],
                "results": [
                    {"lease_id": lease.lease_id, "pr": lease.pr, "kind": result}
                    for lease in leases
                    if result
                ],
                "available_engines": ["claude_sonnet", "claude_opus"],
            }
        )
    )


def _actions(decision: ModelLandingDecision) -> list[tuple[str, str]]:
    return [(a.kind.value, a.subject) for a in decision.actions]


def _sent(decision: ModelLandingDecision) -> list[tuple[str, str]]:
    """The actions other than the bookkeeping of the lease itself."""
    return [a for a in _actions(decision) if a[0] not in {"discard_result", "kill"}]


def _leased() -> ModelLandingDecision:
    first = _tick(1, None, _pr())
    assert _actions(first) == [("dispatch_worker", KEY)]
    return first


@pytest.mark.parametrize("result", [None, "waiting_ci"])
def test_a_finished_lease_sends_no_worker_on_the_tick_that_releases_it(
    result: str | None,
) -> None:
    released = _tick(2, _leased(), _pr(), ended=True, result=result)
    assert not released.next_state.leases
    assert _sent(released) == []


def test_the_next_tick_applies_the_gate_of_the_running_checks() -> None:
    released = _tick(2, _leased(), _pr(), ended=True)
    held = _tick(3, released, _pr(**GATED))
    assert _sent(held) == []
    finished = _tick(4, held, _pr())
    assert _sent(finished) == [("dispatch_worker", KEY)]


def test_a_finished_lease_on_a_behind_head_updates_nothing() -> None:
    released = _tick(2, _leased(), _pr(merge_state="behind"), ended=True)
    assert _sent(released) == []


def test_a_finished_lease_on_a_rerunnable_red_reruns_nothing() -> None:
    released = _tick(2, _leased(), _pr(red_class="cascade"), ended=True)
    assert _sent(released) == []


@pytest.mark.parametrize(
    "facts",
    [
        {"passed_checks": [OTHER_REQUIRED]},
        {"red_checks": [CHECK, OTHER_REQUIRED]},
        {"cancelled_checks": [OTHER_REQUIRED]},
        {"required_contexts": None},
    ],
    ids=["passed", "failed", "cancelled", "required_unread"],
)
def test_a_head_with_no_required_check_left_running_is_worked_on_the_releasing_tick(
    facts: dict[str, Any],
) -> None:
    released = _tick(2, _leased(), _pr(**facts), ended=True)
    assert _sent(released) == [("dispatch_worker", KEY)]


def test_a_green_head_merges_on_the_tick_that_releases_its_lease() -> None:
    green = _pr(ci="green", red_class=None, red_checks=[], merge_state="clean")
    released = _tick(2, _leased(), green, ended=True)
    assert _sent(released) == [("merge", KEY)]


def test_a_conflict_with_no_red_check_is_worked_on_the_releasing_tick() -> None:
    conflict = _pr(
        ci="pending", red_class=None, red_checks=[], merge_state="conflicting"
    )
    released = _tick(2, _leased(), conflict, ended=True)
    assert _sent(released) == [("dispatch_worker", KEY)]


def test_another_red_head_is_still_worked_on_the_releasing_tick() -> None:
    released = _tick(
        2,
        _leased(),
        _pr(),
        _pr(OTHER, OTHER_HEAD, red_checks=[OTHER_REQUIRED], required_contexts=None),
        ended=True,
    )
    assert _sent(released) == [("dispatch_worker", OTHER)]


def test_a_released_red_head_joins_no_shared_cause_that_tick() -> None:
    shared = {"red_annotations": {CHECK: ANNOTATION}}
    first = _tick(1, None, _pr(**shared))
    others = (_pr(OTHER, OTHER_HEAD, **shared), _pr(THIRD, THIRD_HEAD, **shared))
    released = _tick(2, first, _pr(**shared), *others, ended=True)
    # Three members make a shared cause, and the released head is not one of them.
    assert not released.next_state.causes
    assert KEY not in [subject for _, subject in _sent(released)]


def test_a_released_red_head_that_parks_gets_no_cause_worker_that_tick() -> None:
    shared = {"red_annotations": {CHECK: ANNOTATION}}
    decision = _tick(1, None, _pr(**shared))
    number = 1
    # Spend the whole engine ladder: each lease ends with no result, and the next
    # worker goes out on the tick after it.
    while not any(r.parked_head for r in decision.next_state.records):
        assert number < 20
        if not decision.next_state.leases:
            number += 1
            decision = _tick(number, decision, _pr(**shared))
        number += 1
        decision = _tick(number, decision, _pr(**shared), ended=True)
    assert _sent(decision) == []
    later = _tick(number + 1, decision, _pr(**shared))
    assert [kind for kind, _ in _sent(later)] == ["dispatch_worker"]
