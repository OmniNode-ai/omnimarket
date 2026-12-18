# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing queue plan compute: the queue jump, the red-base dequeue and the red-base gate clock.

The recorded controller ticks 16464 to 16763 hold no queue_jump and no red_base_dequeue row, so each case
below is built from the landing controller script's own rule (cause_fix_queue_jumps, red_base_dequeues,
red_base_gate_clock and gated_bases), one row per kind and outcome the script writes to its decision log.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_queue_plan_compute.handlers.handler_pr_landing_queue_plan import (
    HandlerPrLandingQueuePlan,
)
from omnimarket.nodes.node_pr_landing_queue_plan_compute.models.model_landing_queue_plan import (
    ModelLandingQueuePlanRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-15T12:00:00Z"
FIX = "omnibase_infra#5214"
PEER = "omnibase_infra#5238"
KEY = "omnibase_infra:dev"
HEAD_FIX = "f" * 40
HEAD_PEER = "a" * 40


def _live(short: str, head: str, **kw: Any) -> dict[str, Any]:
    base = {
        "short": short,
        "head": head,
        "state": "OPEN",
        "queued": True,
        "base": "dev",
        "base_key": KEY,
        "queue_base": True,
        "rollup": "SUCCESS",
        "base_block_checks": [],
    }
    base.update(kw)
    return base


def _request(**kw: Any) -> ModelLandingQueuePlanRequest:
    body: dict[str, Any] = {
        "now": NOW,
        "live": [
            _live(FIX, HEAD_FIX),
            _live(PEER, HEAD_PEER, base_block_checks=["Lockfile CVE Scan"]),
        ],
        "declared_fixes": {FIX: "cause lease"},
        "fix_checks": {FIX: ["Lockfile CVE Scan"]},
    }
    body.update(kw)
    return ModelLandingQueuePlanRequest.model_validate(body)


def _plan(**kw: Any) -> Any:
    return HandlerPrLandingQueuePlan().handle(_request(**kw))


def test_queue_jump_chosen_for_a_queued_declared_fix_and_row_written_on_outcome() -> (
    None
):
    plan = _plan(live=[_live(FIX, HEAD_FIX)])
    assert [(j.short, j.head) for j in plan.jumps] == [(FIX, HEAD_FIX)]
    done = _plan(
        live=[_live(FIX, HEAD_FIX)],
        outcomes={
            f"queue_jump:{FIX}": {"outcome": "jumped", "detail": "moved to front"}
        },
    )
    (row,) = done.rows
    assert (row.kind, row.subject, row.outcome, row.head_sha) == (
        "queue_jump",
        FIX,
        "jumped",
        HEAD_FIX,
    )
    assert row.detail == "moved to front; cause fix (cause lease)"
    assert done.jump_memory[FIX].head == HEAD_FIX


def test_queue_jump_failed_outcome_is_a_row_and_is_retried_next_tick() -> None:
    done = _plan(
        live=[_live(FIX, HEAD_FIX)],
        outcomes={
            f"queue_jump:{FIX}": {"outcome": "error", "detail": "RuntimeError: x"}
        },
    )
    assert [r.outcome for r in done.rows] == ["error"]
    assert FIX not in done.jump_memory
    again = _plan(live=[_live(FIX, HEAD_FIX)], jump_memory=done.jump_memory)
    assert [j.short for j in again.jumps] == [FIX]


def test_queue_jump_once_per_head_inside_the_window_and_again_after_it() -> None:
    mem = {FIX: {"head": HEAD_FIX, "at": "2026-12-15T11:30:00Z"}}
    assert _plan(live=[_live(FIX, HEAD_FIX)], jump_memory=mem).jumps == ()
    old = {FIX: {"head": HEAD_FIX, "at": "2026-12-15T10:30:00Z"}}
    assert len(_plan(live=[_live(FIX, HEAD_FIX)], jump_memory=old).jumps) == 1
    moved = {FIX: {"head": "b" * 40, "at": "2026-12-15T11:30:00Z"}}
    assert len(_plan(live=[_live(FIX, HEAD_FIX)], jump_memory=moved).jumps) == 1


def test_queue_jump_skips_an_unqueued_closed_or_no_queue_base_fix() -> None:
    for kw in (
        {"queued": False},
        {"state": "CLOSED"},
        {"queue_base": False},
        {"base": ""},
    ):
        assert _plan(live=[_live(FIX, HEAD_FIX, **kw)]).jumps == (), kw


def test_queue_jump_waits_for_a_peer_fix_that_jumped_inside_the_window_and_still_holds() -> (
    None
):
    other = "omnibase_infra#5300"
    mem = {other: {"head": "c" * 40, "at": "2026-12-15T11:50:00Z"}}
    live = [_live(FIX, HEAD_FIX), _live(other, "c" * 40)]
    plan = _plan(
        live=live,
        declared_fixes={FIX: "cause lease", other: "cause lease"},
        jump_memory=mem,
    )
    assert [j.short for j in plan.jumps] == []
    # the peer's head moved on: its jump no longer holds the queue
    live = [_live(FIX, HEAD_FIX), _live(other, "d" * 40)]
    plan = _plan(
        live=live,
        declared_fixes={FIX: "cause lease", other: "cause lease"},
        jump_memory=mem,
    )
    assert FIX in [j.short for j in plan.jumps]


def test_queue_red_base_dequeue_takes_a_peer_out_while_the_fix_holds_the_gate() -> None:
    plan = _plan()
    assert plan.gates == {KEY: FIX}
    assert [(d.short, d.head, d.gate, d.fix) for d in plan.dequeues] == [
        (PEER, HEAD_PEER, KEY, FIX)
    ]
    done = _plan(
        outcomes={
            f"red_base_dequeue:{PEER}": {
                "outcome": "dequeued",
                "detail": "left the queue",
            }
        }
    )
    (row,) = [r for r in done.rows if r.kind == "red_base_dequeue"]
    assert (row.subject, row.outcome, row.head_sha, row.red_base_gate) == (
        PEER,
        "dequeued",
        HEAD_PEER,
        KEY,
    )
    assert (
        row.detail == f"left the queue; red base {KEY}: cause fix {FIX} enqueues alone"
    )
    assert done.dequeue_memory[PEER].head == HEAD_PEER
    # one dequeue per head per hour
    again = _plan(dequeue_memory=done.dequeue_memory)
    assert again.dequeues == ()


def test_queue_red_base_dequeue_error_outcome_is_a_row_and_retried() -> None:
    done = _plan(
        outcomes={f"red_base_dequeue:{PEER}": {"outcome": "error", "detail": ""}}
    )
    assert [r.outcome for r in done.rows if r.kind == "red_base_dequeue"] == ["error"]
    assert PEER not in done.dequeue_memory
    assert len(_plan(dequeue_memory=done.dequeue_memory).dequeues) == 1


def test_queue_red_base_gate_needs_check_provenance_and_a_queue_base() -> None:
    assert _plan(fix_checks={FIX: ["Some Other Check"]}).gates == {}
    assert _plan(fix_checks={}).dequeues == ()
    live = [
        _live(FIX, HEAD_FIX, queue_base=False),
        _live(PEER, HEAD_PEER, base_block_checks=["Lockfile CVE Scan"]),
    ]
    assert _plan(live=live).gates == {}


def test_queue_red_base_gate_is_lifted_when_the_fix_reads_red_on_its_own_checks() -> (
    None
):
    live = [
        _live(FIX, HEAD_FIX, rollup="FAILURE"),
        _live(PEER, HEAD_PEER, base_block_checks=["Lockfile CVE Scan"]),
    ]
    plan = _plan(live=live)
    assert plan.gates == {}
    assert plan.dequeues == ()


def test_queue_red_base_gate_clock_starts_keeps_and_expires_after_an_hour() -> None:
    first = _plan()
    assert first.gate_memory[KEY].since == NOW
    assert first.gate_memory[KEY].expired is False
    held = _plan(
        gate_memory={
            KEY: {
                "fix": FIX,
                "head": HEAD_FIX,
                "since": "2026-12-15T11:30:00Z",
                "expired": False,
            }
        }
    )
    assert held.gate_memory[KEY].since == "2026-12-15T11:30:00Z"
    assert held.gates == {KEY: FIX}
    old = {
        KEY: {
            "fix": FIX,
            "head": HEAD_FIX,
            "since": "2026-12-15T11:00:00Z",
            "expired": False,
        }
    }
    lifted = _plan(gate_memory=old)
    assert lifted.gates == {}
    assert lifted.dequeues == ()
    assert lifted.gate_memory[KEY].expired is True
    (row,) = [r for r in lifted.rows if r.kind == "red_base_gate_expired"]
    assert (row.subject, row.outcome, row.head_sha, row.red_base_gate) == (
        FIX,
        "lifted",
        HEAD_FIX,
        KEY,
    )
    assert "held it 60m since 2026-12-15T11:00:00Z" in row.detail
    # the row is written once, the tick the gate lifts
    again = _plan(gate_memory={KEY: lifted.gate_memory[KEY].model_dump()})
    assert [r for r in again.rows if r.kind == "red_base_gate_expired"] == []
    assert again.gates == {}


def test_queue_red_base_gate_clock_restarts_on_a_new_fix_head_and_forgets_a_lifted_base() -> (
    None
):
    old = {
        KEY: {
            "fix": FIX,
            "head": "9" * 40,
            "since": "2026-12-15T09:00:00Z",
            "expired": True,
        }
    }
    plan = _plan(gate_memory=old)
    assert plan.gate_memory[KEY].since == NOW
    assert plan.gates == {KEY: FIX}
    gone = _plan(live=[_live(FIX, HEAD_FIX)], gate_memory=old)
    assert gone.gate_memory == {}


def test_queue_plan_is_deterministic_in_any_input_order() -> None:
    live = [
        _live(PEER, HEAD_PEER, base_block_checks=["Lockfile CVE Scan"]),
        _live(FIX, HEAD_FIX),
    ]
    a = _plan(live=live)
    b = _plan(live=list(reversed(live)))
    assert a == b
