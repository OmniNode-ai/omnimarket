# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One blocked worker result sends the next worker; two in a row at one head and red set park the head.

The landing controller's model requires the next worker (``LandingController.tla``, L2: "Not blocked, no
live worker, budget left: dispatched again after a timeout or an invalid result"; ``Blocked`` there is an
``external_blocker`` with a ref, never a bare ``blocked``). Its ``SuppressAny`` constant is this file's
former rule, a hold at the first blocked result, kept in the model as the mutation that breaks L2. Two in
a row spend the ladder, so the head parks as any exhausted head does: the park names an owner every tick.

Read on the live controller from 2026-09-29 to 2026-12-23: 5250 workers followed one bare blocked result at
the same head and 1124 of them submitted a verified fix (OMN-28075). A hold at the first result loses those
and leaves the head with no worker, no park and no owner.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingDegradedReason,
)
from tests.unit.nodes.node_pr_landing_decision_compute.landing_world import (
    run_scenario,
)

PR = "acme/app#1"
RED = {"ci": "red", "red_class": "product", "red_checks": ["unit", "dod-verify"]}


def _blocked_then_exit() -> list[dict[str, Any]]:
    return [
        {"worker_result": {"pr": PR, "kind": "blocked"}},
        {"process_exit": {"pr": PR}},
    ]


def _dispatches(decision: Any) -> int:
    return sum(
        1 for a in decision.actions if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    )


def _twice_blocked(*after: dict[str, Any]) -> Any:
    """Two blocked results in a row at one head and red set, then the ticks of ``after``."""
    return run_scenario(
        {
            "id": "blocked-twice",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {"events": _blocked_then_exit()},
                *after,
            ],
        }
    )


@pytest.mark.unit
def test_one_blocked_result_sends_the_next_worker_that_tick_and_holds_nothing() -> None:
    world = run_scenario(
        {
            "id": "blocked-once",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [{}, {"events": _blocked_then_exit()}],
        }
    )
    assert [_dispatches(d) for d in world.decisions] == [1, 1]
    assert world.decisions[-1].blocked_holds == ()


@pytest.mark.unit
def test_two_blocked_results_at_one_head_dispatch_no_more_and_hold_once() -> None:
    world = _twice_blocked({}, {}, {})
    assert [_dispatches(d) for d in world.decisions] == [1, 1, 0, 0, 0, 0]
    holds = [h for d in world.decisions for h in d.blocked_holds]
    assert len(holds) == 1
    assert holds[0].red_checks == ("dod-verify", "unit")
    assert holds[0].reason == "bare_blocked"


@pytest.mark.unit
def test_every_tick_of_a_held_head_names_its_owner() -> None:
    """A head with no worker is never silent: each tick reports the park and who owns it."""
    world = _twice_blocked({}, {})
    for decision in world.decisions[2:]:
        [row] = [d for d in decision.degraded if d.subject == PR]
        assert row.reason is EnumLandingDegradedReason.ESCALATION_EXHAUSTED
        assert row.owner is not None


@pytest.mark.unit
def test_a_changed_head_dispatches_again() -> None:
    world = _twice_blocked(
        {},
        {
            "events": [
                {"member_push": {"pr": PR}},
                {"ci": {"pr": PR, "result": "red", "red_checks": RED["red_checks"]}},
            ]
        },
    )
    assert _dispatches(world.decisions[-1]) == 1
    [record] = [r for r in world.decisions[-1].next_state.records if r.pr == PR]
    assert (record.blocked_head, record.blocked_red_checks, record.blocked_reason) == (
        None,
        (),
        "",
    )


@pytest.mark.unit
def test_a_changed_red_set_at_the_same_head_dispatches_again() -> None:
    world = _twice_blocked(
        {},
        {"events": [{"ci": {"pr": PR, "result": "red", "red_checks": ["lint"]}}]},
    )
    assert _dispatches(world.decisions[-1]) == 1


@pytest.mark.unit
def test_a_head_still_running_its_checks_keeps_the_hold() -> None:
    """Only another red set ends the park; a head read pending with no reds is not one."""
    world = _twice_blocked(
        {}, {"events": [{"ci": {"pr": PR, "result": "pending", "red_checks": []}}]}
    )
    assert _dispatches(world.decisions[-1]) == 0
    assert [d.subject for d in world.decisions[-1].degraded] == [PR]


@pytest.mark.unit
def test_two_blocked_results_with_another_result_between_climb_the_whole_ladder() -> (
    None
):
    """Not in a row: the head parks on the third failure, as every ladder does, with no hold row."""
    world = run_scenario(
        {
            "id": "blocked-not-in-a-row",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {
                    "events": [
                        {"worker_result": {"pr": PR, "kind": "merged"}},
                        {"process_exit": {"pr": PR}},
                    ]
                },
                {"events": _blocked_then_exit()},
            ],
        }
    )
    assert [_dispatches(d) for d in world.decisions] == [1, 1, 1, 0]
    assert all(d.blocked_holds == () for d in world.decisions)
