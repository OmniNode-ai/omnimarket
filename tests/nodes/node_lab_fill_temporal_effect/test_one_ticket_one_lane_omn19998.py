# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two lines of one ticket never both claim across passes (OMN-19998).

A pass took one line of a ticket, and the next pass, or a pass running beside it, took the other: on 2026-12-24 two
lines of one ticket both held claims.
"""

from __future__ import annotations

from collections.abc import Collection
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
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
_BRIEF = "fix {n}\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1"
QUEUE = "".join(
    f"q-{n}\tOMN-1\tomnimarket\tlab\t-\t{_BRIEF.format(n=n)}\tsonnet\n"
    for n in ("a", "b")
)
BOUNDS = lane_queue.ModelLaneQueueBounds(
    shortfall_percent=25,
    max_parallel=2,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


class _Lab:
    def __init__(self) -> None:
        self.now = T0
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))

    def plan(
        self,
        run: str,
        *,
        claimed: Collection[str] = (),
        busy: Collection[str] = (),
    ) -> tuple[str, ...]:
        return plan_tick(
            self.queue,
            placer=run,
            room=6,
            claimed=claimed,
            now=self.now,
            bounds=BOUNDS,
            busy_tickets=busy,
            places=HandlerQueuePlaces(),
        ).take


def test_a_pass_beside_the_one_holding_a_ticket_takes_no_line_of_it() -> None:
    lab = _Lab()
    assert lab.plan("run-1") == ("q-a",)
    assert lab.plan("run-2") == ()


def test_a_line_sent_and_not_yet_claimed_holds_its_ticket() -> None:
    lab = _Lab()
    lab.plan("run-1")
    assert lab.queue.mark_started("q-a", "run-1")
    assert lab.queue.complete("q-a", "run-1")
    lab.now = T0 + timedelta(seconds=60)
    assert lab.plan("run-2") == ()


def test_a_send_with_no_answer_holds_its_ticket_until_it_settles() -> None:
    lab = _Lab()
    lab.plan("run-1")
    assert lab.queue.mark_started("q-a", "run-1")
    lab.now = T0 + timedelta(seconds=700)
    assert lab.plan("run-2") == ()


def test_a_running_lane_holds_its_ticket_and_frees_it_when_it_ends() -> None:
    lab = _Lab()
    lab.plan("run-1")
    assert lab.queue.complete("q-a", "run-1")
    lab.now = T0 + timedelta(seconds=1200)
    assert lab.plan("run-2", claimed={"q-a"}, busy={"OMN-1"}) == ()
    assert lab.plan("run-3", claimed={"q-a"}) == ("q-b",)


def test_a_waiting_p0_line_held_back_by_its_ticket_says_so() -> None:
    lab = _Lab()
    lab.queue.enqueue_documents(
        lane_queue.read_lines(
            f"q-p0\tOMN-1\tomnimarket\tlab\t-\tpriority: P0\\n{_BRIEF.format(n='p0')}\tsonnet\n"
        )
    )
    plan = plan_tick(
        lab.queue,
        placer="run-1",
        room=6,
        claimed=set(),
        now=lab.now,
        bounds=BOUNDS,
        busy_tickets={"OMN-1"},
        places=HandlerQueuePlaces(),
    )
    assert plan.take == ()
    assert [(u.lane, u.reason) for u in plan.p0_unplaced] == [
        ("q-p0", "not taken: another lane or line holds its ticket, or took its lease")
    ]
