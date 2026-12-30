# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line is launched only by the attempt that marked it started; a later attempt holds it and never sends it again."""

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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmissionRequest,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
RUN = "lane-queue-fill-run"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)
LINE = "a\tOMN-1\tomnimarket\tlab\t-\tfix it\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet"


def _queue(
    store: InMemoryFloorStateStore, verb: str, attempt: int
) -> HandlerFloorFillWorkQueue:
    admitted = HandlerQueueStepAdmission().handle(
        ModelQueueStepAdmissionRequest(
            verb=verb,
            env={
                "ONEX_RUN_STEP_KEY": f"{RUN}/step",
                "ONEX_RUN_STEP_ATTEMPT": str(attempt),
                "PATH": "/usr/bin:/bin",
            },
            config={
                "second_filler": {"job": "fill-tick", "read_argv": ["true"]},
                "lane_rows": {"timeout_seconds": 30},
            },
            store=store,
        )
    )
    return HandlerFloorFillWorkQueue(
        store=admitted.store, now=lambda: T0, lease_ttl_seconds=600
    )


def _launch(
    queue: HandlerFloorFillWorkQueue, sent: list[str], *, fill: int | None = None
) -> lane_queue.ModelLaneQueueLaunch:
    def place(line: lane_queue.ModelLaneQueueLine) -> None:
        sent.append(line.lane)

    return lane_queue.launch_tick(
        lane_queue.ModelLaneQueuePlan(
            placer=RUN, take=("a",), room=1, leased=1, pending=1
        ),
        queue,
        place,
        BOUNDS,
        start_by=T0 + timedelta(minutes=5),
        now=lambda: T0,
        fill=fill,
    )


def _leased() -> InMemoryFloorStateStore:
    store = InMemoryFloorStateStore()
    plan = _queue(store, "queue-plan", 1)
    plan.enqueue_documents({"a": LINE})
    assert plan.lease("a", RUN)
    return store


@pytest.mark.parametrize("fill", [None, 0])
def test_only_the_marking_attempt_launches(fill: int | None) -> None:
    store = _leased()
    sent: list[str] = []
    _launch(_queue(store, "queue-place", 1), sent)

    later = _queue(store, "queue-place", 2)
    _launch(later, sent, fill=fill)
    assert later.clear_started("a", RUN) is False
    _launch(_queue(store, "queue-place", 3), sent)

    assert sent == ["a"]
    row = later.row("a")
    assert row is not None
    assert row["state"] == "leased"
    assert row["started_at"]


def test_only_the_marking_attempt_launches_and_may_settle_its_own_line() -> None:
    store = _leased()
    marking = _queue(store, "queue-place", 1)
    assert marking.mark_started("a", RUN)

    assert marking.release("a", RUN, "the runner refused it")
