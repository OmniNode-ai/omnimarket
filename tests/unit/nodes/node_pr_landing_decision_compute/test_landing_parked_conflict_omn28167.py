# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A parked head that turns conflicting with its base is given a worker.

A park holds identical work off a head until the head, its blockers or its required failures change. A merge
conflict is new work: no result read before it was about that conflict. One head gets one such release for each
time it turns conflicting, so a worker that cannot resolve the conflict parks the head again.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingBriefClass,
    EnumLandingDegradedReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    ModelLandingControllerState,
    ModelLandingPrRecord,
)
from tests.unit.nodes.node_pr_landing_decision_compute.landing_world import (
    LandingWorld,
    run_scenario,
)

PR = "acme/app#1"
RED = {"ci": "red", "red_class": "product", "red_checks": ["unit"]}


def _blocked_then_exit() -> list[dict[str, Any]]:
    return [
        {"worker_result": {"pr": PR, "kind": "blocked"}},
        {"process_exit": {"pr": PR}},
    ]


def _reads(state: str) -> dict[str, Any]:
    return {"events": [{"merge_state": {"pr": PR, "state": state}}]}


def _parked(*after: dict[str, Any], **pr_fields: Any) -> LandingWorld:
    """Two blocked results park the head on the third tick; then the ticks of ``after``."""
    return run_scenario(
        {
            "id": "parked-then",
            "world": {"prs": [{"pr": PR, **RED, **pr_fields}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {"events": _blocked_then_exit()},
                *after,
            ],
        }
    )


def _workers(world: LandingWorld) -> list[int]:
    return [
        sum(
            1
            for a in d.actions
            if a.kind is EnumLandingActionKind.DISPATCH_WORKER and a.subject == PR
        )
        for d in world.decisions
    ]


def _record(world: LandingWorld) -> ModelLandingPrRecord:
    [record] = [r for r in world.decisions[-1].next_state.records if r.pr == PR]
    return record


@pytest.mark.unit
def test_a_parked_head_that_turns_conflicting_is_given_a_conflict_worker() -> None:
    world = _parked({}, _reads("conflicting"))
    assert _workers(world) == [1, 1, 0, 0, 1]
    [action] = [
        a
        for a in world.decisions[-1].actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    ]
    assert action.brief is not None
    assert action.brief.brief_class is EnumLandingBriefClass.CONFLICT_MECHANICAL
    assert action.head_sha == world.head_sha(PR, "h1")
    record = _record(world)
    assert (record.parked_head, record.ladder_index, record.blocked_head) == (
        None,
        0,
        None,
    )
    assert world.decisions[-1].degraded == ()


@pytest.mark.unit
def test_a_head_parked_by_a_spent_ladder_is_released_the_same_way() -> None:
    """Not only a confirmed block: three workers that exit with no result park too."""
    exit_only = {"events": [{"process_exit": {"pr": PR}}]}
    world = run_scenario(
        {
            "id": "parked-by-exits",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                exit_only,
                exit_only,
                exit_only,
                {},
                _reads("conflicting"),
            ],
        }
    )
    assert _workers(world)[-2:] == [0, 1]


@pytest.mark.unit
def test_a_green_parked_head_that_turns_conflicting_is_given_a_worker() -> None:
    """A head parked on conflict-free work that then went green still needs the conflict resolved."""
    world = _parked(
        {"events": [{"ci": {"pr": PR, "result": "pending", "red_checks": []}}]},
        _reads("conflicting"),
    )
    assert _workers(world) == [1, 1, 0, 0, 1]


@pytest.mark.unit
def test_a_head_parked_while_conflicting_stays_parked() -> None:
    world = _parked({}, {}, merge_state="conflicting")
    assert _workers(world) == [1, 1, 0, 0, 0]
    assert [d.reason for d in world.decisions[-1].degraded] == [
        EnumLandingDegradedReason.ESCALATION_EXHAUSTED
    ]


@pytest.mark.unit
def test_the_conflict_worker_that_fails_parks_the_head_again_for_good() -> None:
    """One release per conflict, even when the second park reads no merge state."""
    world = _parked(
        _reads("conflicting"),
        {"events": _blocked_then_exit()},
        {
            "events": [
                {"merge_state": {"pr": PR, "state": "unknown"}},
                *_blocked_then_exit(),
            ]
        },
        _reads("conflicting"),
        {},
    )
    assert _workers(world) == [1, 1, 0, 1, 1, 0, 0, 0]
    assert _record(world).parked_head == world.head_sha(PR, "h1")


@pytest.mark.unit
@pytest.mark.parametrize("at_park", ["unknown", "blocked"])
def test_a_head_parked_while_it_reads_no_conflict_is_released_by_one(
    at_park: str,
) -> None:
    """A red head often reads blocked; a conflict seen after that park is still new."""
    world = _parked(_reads("conflicting"), merge_state=at_park)
    assert _workers(world) == [1, 1, 0, 1]


@pytest.mark.unit
def test_a_park_lifted_for_another_reason_does_not_spend_the_conflict() -> None:
    """A changed red set lifts the park; the next park still answers to a conflict."""
    world = _parked(
        {"events": [{"ci": {"pr": PR, "result": "red", "red_checks": ["lint"]}}]},
        {"events": _blocked_then_exit()},
        {"events": _blocked_then_exit()},
        _reads("conflicting"),
        merge_state="blocked",
    )
    assert _workers(world) == [1, 1, 0, 1, 1, 0, 1]


@pytest.mark.unit
def test_a_parked_companion_is_not_a_product_head() -> None:
    """A companion parks by the same ladder and has no merge state to record."""
    companion = "acme/occ#9"
    exit_only = {"events": [{"process_exit": {"pr": companion}}]}
    world = run_scenario(
        {
            "id": "parked-companion",
            "world": {
                "prs": [{"pr": PR, "ci": "pending"}],
                "companions": [{"pr": companion, "members": [f"{PR}@h1"], "ci": "red"}],
            },
            "ticks": [{}, exit_only, exit_only, exit_only],
        }
    )
    [record] = [r for r in world.decisions[-1].next_state.records if r.pr == companion]
    assert record.parked_head == world.head_sha(companion, "h1")
    assert record.parked_conflict_head is None


@pytest.mark.unit
def test_a_clean_head_with_no_history_gets_no_stored_record() -> None:
    world = run_scenario(
        {
            "id": "clean-no-history",
            "world": {"prs": [{"pr": PR, "ci": "pending"}]},
            "ticks": [{}, {}],
        }
    )
    assert world.decisions[-1].next_state.records == ()


@pytest.mark.unit
@pytest.mark.parametrize("unread", ["unknown", "blocked"])
def test_a_reading_that_does_not_show_a_clean_merge_keeps_the_conflict_spent(
    unread: str,
) -> None:
    world = _parked(_reads(unread), _reads("conflicting"), merge_state="conflicting")
    assert _workers(world) == [1, 1, 0, 0, 0]


@pytest.mark.unit
@pytest.mark.parametrize("clear", ["clean", "behind"])
def test_a_conflict_that_ends_and_returns_is_a_new_turn(clear: str) -> None:
    # A merge queue base takes no branch update, so a behind head keeps its head and its park.
    world = _parked(
        _reads(clear),
        _reads("conflicting"),
        merge_state="conflicting",
        merge_queue=True,
    )
    assert _workers(world) == [1, 1, 0, 0, 1]


@pytest.mark.unit
@pytest.mark.parametrize("state", ["unknown", "blocked", "clean"])
def test_a_parked_head_that_does_not_turn_conflicting_stays_parked(state: str) -> None:
    world = _parked(_reads(state), {})
    assert _workers(world) == [1, 1, 0, 0, 0]


@pytest.mark.unit
def test_the_same_conflict_read_twice_sends_one_worker() -> None:
    world = _parked(_reads("conflicting"), _reads("conflicting"), {})
    assert _workers(world) == [1, 1, 0, 1, 0, 0]


@pytest.mark.unit
def test_a_release_refused_a_worker_this_tick_sends_it_on_the_next() -> None:
    """Load over the pause line refuses the dispatch; the release is not lost."""
    world = _parked(
        {
            "events": [
                {"load": {"load1": 1000.0}},
                {"merge_state": {"pr": PR, "state": "conflicting"}},
            ]
        },
        {"events": [{"load": {"load1": 0.0}}]},
    )
    assert _workers(world) == [1, 1, 0, 0, 1]


@pytest.mark.unit
def test_a_held_parked_head_that_turns_conflicting_waits_for_the_release() -> None:
    world = _parked(
        {
            "events": [
                {"hold": {"pr": PR}},
                {"merge_state": {"pr": PR, "state": "conflicting"}},
            ]
        },
        {"events": [{"release": {"pr": PR}}]},
    )
    assert _workers(world) == [1, 1, 0, 0, 1]


@pytest.mark.unit
def test_a_closed_parked_head_that_reads_conflicting_gets_no_worker() -> None:
    world = _parked(
        {
            "events": [
                {"member_close": {"pr": PR}},
                {"merge_state": {"pr": PR, "state": "conflicting"}},
            ]
        }
    )
    assert _workers(world) == [1, 1, 0, 0]


@pytest.mark.unit
def test_a_parked_head_with_an_open_parent_is_released_and_waits_for_it() -> None:
    parent = "acme/app#2"
    world = run_scenario(
        {
            "id": "parked-under-parent",
            "world": {
                "prs": [{"pr": PR, **RED}, {"pr": parent, "ci": "pending"}],
            },
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {"events": _blocked_then_exit()},
            ],
        }
    )
    world.prs[PR].parents = (parent,)
    world.step({"events": [{"merge_state": {"pr": PR, "state": "conflicting"}}]})
    assert _workers(world)[-1] == 0
    world.step({"events": [{"member_merged_elsewhere": {"pr": parent}}]})
    assert _workers(world)[-1] == 1


@pytest.mark.unit
def test_the_stored_record_names_the_conflict_only_when_there_is_one() -> None:
    clean = _parked({})
    assert "parked_conflict_head" not in _record(clean).model_dump(mode="json")
    conflicting = _parked({}, merge_state="conflicting")
    state = conflicting.decisions[-1].next_state
    reread = ModelLandingControllerState.model_validate_json(state.model_dump_json())
    [record] = [r for r in reread.records if r.pr == PR]
    assert record.parked_conflict_head == conflicting.head_sha(PR, "h1")
