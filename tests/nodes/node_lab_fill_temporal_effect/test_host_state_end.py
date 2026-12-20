# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start that ended on a host-state exit 75 is reopened without spending a send, up to a cap."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    host_state_end,
    lane_queue,
)
from tests.nodes.node_lab_fill_temporal_effect import recorded_host_state_rows

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 18, 11, 0, tzinfo=UTC)
STATUS = "watcher-state-unavailable"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    shortfall_percent=25,
    max_parallel=2,
    max_attempts=3,
    settle_seconds=60,
    claim_grace_seconds=60,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


BRIEF = "fix a\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1"


class _Recording(HandlerFloorFillWorkQueue):
    """The work queue, noting the reason of every reopen."""

    reasons: list[str]

    def reopen(self, item: str, reason: str, *, spend: bool = True) -> bool:
        self.reasons.append(reason)
        return super().reopen(item, reason, spend=spend)


class _Queue:
    def __init__(self, lane: str = "q-a") -> None:
        self.lane = lane
        self.now = T0
        self.queue = _Recording(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.reasons = []
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                f"{lane}\tOMN-1\tomnimarket\tlab\t-\t{BRIEF}\tsonnet\n"
            )
        )
        self.told: list[str] = []

    @property
    def reopened(self) -> list[str]:
        return self.queue.reasons

    def tick(self, host_state: dict[str, tuple[datetime, str]]) -> None:
        plan = lane_queue.plan_tick(
            self.queue,
            placer="run",
            room=1,
            claimed=set(),
            now=self.now,
            bounds=BOUNDS,
            host_state=host_state,
            on_refused=lambda _l, _t, reason: self.told.append(reason),
        )
        lane_queue.launch_tick(
            plan,
            self.queue,
            lambda _line: (0, "PLACED"),
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
        )

    def end_on_host_state(self) -> None:
        """Place, let the grace pass, then tick with an exit 75 row newer than the send."""
        self.now += timedelta(seconds=10)
        self.tick({})
        self.now += timedelta(seconds=120)
        self.tick({self.lane: (self.now - timedelta(seconds=30), STATUS)})

    def row(self) -> dict[str, object]:
        return self.queue.row(self.lane) or {}


def test_host_state_end_not_counted() -> None:
    q = _Queue()
    q.end_on_host_state()
    q.end_on_host_state()
    row = q.row()
    assert row["state"] != "refused", row
    assert int(str(row.get("restarts", 0))) == 0
    assert len(q.reopened) == 2
    assert all(STATUS in reason for reason in q.reopened)


def test_host_state_end_cap() -> None:
    q = _Queue()
    for _ in range(BOUNDS.max_host_state_ends - 1):
        q.end_on_host_state()
        assert q.row()["state"] != "refused"
    q.end_on_host_state()
    row = q.row()
    assert row["state"] == "refused", row
    assert STATUS in str(row["reason"])
    assert "6" in str(row["reason"])
    assert q.told
    assert STATUS in q.told[-1]


def test_host_state_recorded_rows() -> None:
    digest = fill._digest(recorded_host_state_rows.ROWS, "marker")
    host_state = host_state_end.newest(digest["host_state"])
    assert set(host_state) == {recorded_host_state_rows.LANE}
    q = _Queue(recorded_host_state_rows.LANE)
    q.tick({})
    for _ in range(2):
        q.now += timedelta(seconds=120)
        q.tick({q.lane: (q.now - timedelta(seconds=30), host_state[q.lane][1])})
    row = q.row()
    assert row["state"] != "refused", row
    assert int(str(row.get("restarts", 0))) == 0
    assert len(q.reopened) == 2
