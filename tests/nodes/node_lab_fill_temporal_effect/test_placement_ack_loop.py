# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4 (OMN-26962): a repair never adds back an ack the line had refused as stale, and keeps both reasons."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
)

pytestmark = pytest.mark.unit

ACK = "ticket-state-ack=OMN-4:merged"
ASKS = (
    "REFUSED OMN-4 has a merged implementation (omnimarket#3); acknowledge it with "
    f"`{ACK}` after reading why the work still stands"
)
STALE = f"REFUSED {ACK} is stale: OMN-4 reads Backlog in Linear"


def test_ack_loop_never_adds_back_an_ack_refused_as_stale() -> None:
    added = judge("fix a", "-", 3, ASKS, attempts=0, max_attempts=4)
    assert added.brief == f"fix a\n{ACK}"
    removed = judge(added.brief, "-", 3, STALE, attempts=1, max_attempts=4)
    assert removed.action == "release"
    assert ACK not in removed.brief
    again = judge(removed.brief, "-", 3, ASKS, attempts=2, max_attempts=4)
    assert ACK not in again.brief
    assert again.action == "refuse"
    recorded = lane_queue.refusal_status_row(
        "q-a", "OMN-4", again.reason, datetime(2026, 12, 22, tzinfo=UTC)
    )
    assert "was stale (OMN-4 reads Backlog" in recorded
    assert "has a merged implementation" in recorded


def test_ack_loop_both_reasons_survive_the_last_counted_try() -> None:
    removed = judge(f"fix a\n{ACK}", "-", 3, STALE, attempts=0, max_attempts=2)
    last = judge(removed.brief, "-", 3, ASKS, attempts=1, max_attempts=2)
    assert last.action == "refuse"
    assert ACK not in last.brief
    assert last.reason.startswith("attempts=2: ")
    assert "reads Backlog" in last.reason
    assert "has a merged implementation" in last.reason


def test_ack_loop_one_answer_refusing_both_ways_records_both_reasons() -> None:
    padding = "REFUSED " + "x" * 400
    verdict = judge(
        "fix a", "-", 3, f"{padding}\n{ASKS}\n{STALE}", attempts=0, max_attempts=4
    )
    assert verdict.action == "refuse"
    assert ACK not in verdict.brief
    assert verdict.reason.startswith("refused both ways: " + ACK)


def test_ack_loop_still_adds_an_ack_for_a_different_state() -> None:
    removed = judge(f"fix a\n{ACK}", "-", 3, STALE, attempts=0, max_attempts=4)
    asks_done = (
        "REFUSED OMN-4 is Done in Linear; acknowledge it with "
        "`ticket-state-ack=OMN-4:Done` after reading why the work still stands"
    )
    verdict = judge(removed.brief, "-", 3, asks_done, attempts=1, max_attempts=4)
    assert verdict.action == "release"
    assert "\nticket-state-ack=OMN-4:Done" in verdict.brief


def test_ack_loop_a_stale_ack_the_brief_does_not_hold_still_ends_the_line() -> None:
    verdict = judge("fix a", "-", 3, STALE, attempts=0, max_attempts=4)
    assert verdict.action == "refuse"


def test_ack_loop_the_queue_remembers_the_stale_ack_between_ticks() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: now, lease_ttl_seconds=600
    )
    queue.enqueue_documents(
        lane_queue.read_lines(
            "q-a\tOMN-4\tomnimarket\tlab\t-\tfix a\\nticket-criteria: OMN-4\\n"
            "> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
        )
    )
    bounds = lane_queue.ModelLaneQueueBounds(
        max_parallel=1,
        max_attempts=4,
        max_stop_answers_in_a_row=3,
        pool_host="lab",
        shortfall_percent=25,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
    )
    answers = iter([ASKS, STALE, ASKS])
    sent: list[bool] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        sent.append(ACK in line.brief)
        return 3, next(answers)

    outcomes = []
    for run in ("run-1", "run-2", "run-3"):
        plan = lane_queue.plan_tick(
            queue,
            placer=run,
            room=6,
            claimed=set(),
            now=now,
            bounds=bounds,
            places=HandlerQueuePlaces(),
        )
        result = lane_queue.launch_tick(
            plan,
            queue,
            place,
            bounds,
            start_by=now + timedelta(days=1),
            now=lambda: now,
        )
        outcomes += [p.outcome for p in result.placements]
    assert sent == [False, True, False]
    assert outcomes == ["release", "release", "refuse"]
    reason = str((queue.row("q-a") or {})["reason"])
    assert "reads Backlog" in reason
    assert "has a merged implementation" in reason
