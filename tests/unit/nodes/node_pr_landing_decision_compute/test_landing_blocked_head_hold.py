# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A confirmed block parks the head. A bare result gets one retry before parking.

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

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingDegradedReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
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


# The first blocked worker on #9657 echoed its dispatch head. The result reader
# retained the head and kind but omitted the worker's no_criterion_to_bind reason.
KEY = "OmniNode-ai/omnimarket#9657"
HEAD = "955861f63786936c39b9e193fec2a76bd3909bab"
GATE = "repo-evidence / dod-verify"
CHECKS = ["CI Summary", "Coverage Sweep Gate", "Repo Evidence Dependency", GATE]
REQUIRED = ["CI Summary", GATE]


def _tick(
    previous: ModelLandingDecision | None = None,
    *,
    result: dict[str, Any] | None = None,
    present: bool = True,
    **changes: Any,
) -> ModelLandingDecision:
    state = previous.next_state if previous else None
    tick = state.last_tick + 1 if state else 1
    pr = {
        "pr": KEY,
        "head_sha": HEAD,
        "state": "open",
        "ci": "red",
        "red_class": "product",
        "red_checks": CHECKS,
        "required_contexts": REQUIRED,
        "merge_state": "blocked",
        "created_at": "2026-12-29T20:00:00Z",
        **changes,
    }
    return decide_landing(
        ModelLandingFacts.model_validate(
            {
                "tick": tick,
                "observed_at": f"2026-12-30T01:{tick:02d}:00Z",
                "prs": [pr] if present else [],
                "state": state.model_dump(mode="json") if state else {"last_tick": 0},
                "results": [result] if result else [],
                "probes": [
                    {
                        "lease_id": le.lease_id,
                        "group_alive": False,
                        "tagged_alive": False,
                    }
                    for le in (state.leases if state else ())
                ],
            }
        )
    )


def _result(first: ModelLandingDecision, **fields: Any) -> dict[str, Any]:
    [lease] = first.next_state.leases
    return {"lease_id": lease.lease_id, "pr": KEY, "kind": "blocked", **fields}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"head_sha": HEAD}, "required_checks"),
        ({"reason": "  no_criterion_to_bind  "}, "no_criterion_to_bind"),
        (
            {"reason": "hook_preflight_blocked", "head_sha": HEAD},
            "hook_preflight_blocked",
        ),
    ],
)
def test_unchanged_blocked_reason_9657_parks_once_with_an_owner(
    fields: dict[str, str],
    reason: str,
) -> None:
    first = _tick()
    assert _dispatches(first) == 1
    result = _result(first, **fields)
    parked = _tick(first, result=result)
    replay = _tick(parked, result=result, red_checks=list(reversed(CHECKS)))
    later = _tick(replay, red_checks=REQUIRED)
    for tick in (parked, replay, later):
        assert _dispatches(tick) == 0
        [owner] = tick.degraded
        assert owner.subject == KEY
        assert owner.owner is not None
        [record] = tick.next_state.records
        assert record.blocked_reason == reason
    [hold] = parked.blocked_holds
    assert (hold.head_sha, hold.red_checks, hold.reason) == (
        HEAD,
        tuple(REQUIRED),
        reason,
    )
    assert replay.blocked_holds == later.blocked_holds == ()
    assert [a.kind for a in replay.actions] == [EnumLandingActionKind.DISCARD_RESULT]


@pytest.mark.unit
@pytest.mark.parametrize(
    "changes",
    [
        {"head_sha": "b" * 40},
        {"red_checks": [GATE], "passed_checks": ["CI Summary"]},
        {"blocker_refs": [{"ref": "upstream", "state": "closed"}]},
    ],
)
def test_unchanged_blocked_reason_ends_on_new_work(changes: dict[str, Any]) -> None:
    first = _tick()
    parked = _tick(first, result=_result(first, reason="no_criterion_to_bind"))
    assert _dispatches(parked) == 0
    resumed = _tick(parked, **changes)
    assert _dispatches(resumed) == 1
    assert resumed.next_state.records[0].blocked_head is None


@pytest.mark.unit
def test_unchanged_blocked_reason_cannot_return_as_a_cause_worker() -> None:
    problem = {GATE: "No matching acceptance criterion"}
    first = _tick(red_annotations=problem)
    parked = _tick(first, result=_result(first, head_sha=HEAD), red_annotations=problem)
    assert _dispatches(parked) == 0
    assert not parked.next_state.causes
    unread = _tick(parked)
    assert _dispatches(unread) == 0
    same = _tick(unread, red_annotations=problem)
    assert _dispatches(same) == 0
    changed = _tick(same, red_annotations={GATE: "Test assertion failed"})
    assert [a.subject for a in changed.actions] == [KEY]


@pytest.mark.unit
def test_a_signature_first_read_after_the_block_keeps_the_park() -> None:
    first = _tick()
    parked = _tick(first, result=_result(first, reason="no_criterion_to_bind"))
    read = _tick(parked, red_annotations={GATE: "No matching acceptance criterion"})
    assert _dispatches(read) == 0


@pytest.mark.unit
def test_a_parked_block_absent_from_the_snapshot_is_passed_over() -> None:
    first = _tick()
    parked = _tick(first, result=_result(first, reason="no_criterion_to_bind"))
    assert _dispatches(_tick(parked, present=False)) == 0


@pytest.mark.unit
def test_a_block_with_no_readable_signature_adds_no_state_key() -> None:
    """An older reader of the stored state refuses a key it does not know."""
    first = _tick()
    parked = _tick(first, result=_result(first, reason="no_criterion_to_bind"))
    [record] = parked.next_state.records
    assert "blocked_signatures" not in record.model_dump(mode="json")


@pytest.mark.unit
def test_two_bare_blocks_park_but_still_join_a_cause() -> None:
    """A bare block names nothing, so its readable failure may still be worked as a cause."""
    problem = {GATE: "No matching acceptance criterion"}
    first = _tick(red_annotations=problem)
    retry = _tick(first, result=_result(first), red_annotations=problem)
    assert _dispatches(retry) == 1
    parked = _tick(retry, result=_result(retry), red_annotations=problem)
    [hold] = parked.blocked_holds
    assert hold.reason == "bare_blocked"
    assert [cause.key for cause in parked.next_state.causes]


@pytest.mark.unit
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"reason": "  "},
        {"reason": "unrelated", "head_sha": "c" * 40},
        {"kind": "external_blocker", "reason": "missing_ref", "head_sha": HEAD},
    ],
)
def test_unconfirmed_block_still_uses_the_ladder(fields: dict[str, Any]) -> None:
    first = _tick()
    retry = _tick(first, result=_result(first, **fields))
    assert _dispatches(retry) == 1
    assert not retry.blocked_holds


@pytest.mark.unit
@pytest.mark.parametrize(
    "changes",
    [{"head_sha": "b" * 40}, {"red_checks": [GATE], "passed_checks": ["CI Summary"]}],
)
def test_late_block_does_not_park_different_work(changes: dict[str, Any]) -> None:
    first = _tick()
    retry = _tick(
        first, result=_result(first, reason="no_criterion_to_bind"), **changes
    )
    assert _dispatches(retry) == 1
    assert not retry.blocked_holds


@pytest.mark.unit
def test_changed_summary_failure_releases_the_block() -> None:
    problem = {"CI Summary": "The lint check failed"}
    first = _tick(red_annotations=problem)
    parked = _tick(
        first, result=_result(first, reason="blocked_on_ci"), red_annotations=problem
    )
    assert _dispatches(parked) == 0
    resumed = _tick(parked, red_annotations={"CI Summary": "The unit tests failed"})
    assert _dispatches(resumed) == 1
    assert resumed.next_state.records[0].blocked_signatures == ()


@pytest.mark.unit
def test_duplicate_required_failures_hold_only_once() -> None:
    first = _tick(red_checks=CHECKS * 2)
    parked = _tick(first, result=_result(first, head_sha=HEAD))
    [hold] = parked.blocked_holds
    assert hold.red_checks == tuple(REQUIRED)
    assert _dispatches(_tick(parked, red_checks=CHECKS * 2)) == 0


@pytest.mark.unit
@pytest.mark.parametrize("changes", [{"present": False}, {"ci": "pending"}])
def test_missing_or_pending_pr_does_not_confirm_a_block(
    changes: dict[str, Any],
) -> None:
    first = _tick()
    observed = _tick(first, result=_result(first, reason="blocked_on_ci"), **changes)
    assert not observed.blocked_holds
    assert _dispatches(observed) == 0


@pytest.mark.unit
@pytest.mark.parametrize("changes", [{"required_contexts": None}, {"red_checks": []}])
def test_echoed_head_alone_cannot_confirm_a_block(changes: dict[str, Any]) -> None:
    first = _tick(**changes)
    retry = _tick(first, result=_result(first, head_sha=HEAD), **changes)
    assert not retry.blocked_holds
    assert retry.next_state.records[0].parked_head is None
