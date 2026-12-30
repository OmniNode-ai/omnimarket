# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored count of ordinary places lets the oldest free ordinary line go ahead of P0 lines, and a held line says why."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    LEASE_PREFIX,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
P0 = "\\npriority: P0"
PLACES_PER_RUN = 4


def _bounds(**extra: Any) -> lane_queue.ModelLaneQueueBounds:
    return lane_queue.ModelLaneQueueBounds(
        max_parallel=1,
        max_attempts=3,
        max_stop_answers_in_a_row=3,
        pool_host="lab",
        shortfall_percent=25,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
        **extra,
    )


def _line(lane: str, ticket: int, mark: str = "") -> str:
    brief = f"fix {lane}{mark}\\nticket-criteria: OMN-{ticket}\\n> AC1: c -- falsifier: f\\nproves: AC1"
    return f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t-\t{brief}\tsonnet\n"


class _Queue:
    def __init__(self) -> None:
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: T0, lease_ttl_seconds=600
        )

    def load(self, text: str) -> None:
        self.queue.enqueue_documents(lane_queue.read_lines(text))

    def version(self, lane: str) -> int:
        return self.store.load(LEASE_PREFIX + lane).version

    def plan(
        self,
        placer: str,
        room: int = PLACES_PER_RUN,
        *,
        busy_tickets: tuple[str, ...] = (),
        busy_prs: tuple[str, ...] = (),
        **bounds: Any,
    ) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            self.queue,
            placer=placer,
            room=room,
            claimed=set(),
            now=T0,
            bounds=_bounds(**bounds),
            busy_tickets=busy_tickets,
            busy_prs=busy_prs,
        )


def _runs(count: int, **bounds: Any) -> list[tuple[str, ...]]:
    """``count`` runs over one older ordinary line, 10 new P0 lines arriving before each; each run places what it took."""
    planted = _Queue()
    planted.load(_line("q-old", 1))
    took = []
    for run in range(count):
        planted.load(
            "".join(_line(f"q-p0-{run}-{n}", 100 + run * 10 + n, P0) for n in range(10))
        )
        placer = f"run-{run}"
        plan = planted.plan(placer, **bounds)
        for lane in plan.take:
            assert planted.queue.complete(lane, placer)
        took.append(plan.take)
    return took


def test_with_no_stored_count_the_ordinary_line_is_never_placed() -> None:
    took = _runs(5)
    assert all(len(take) == PLACES_PER_RUN for take in took)
    assert not any("q-old" in take for take in took)


def test_with_one_ordinary_place_it_is_placed_in_the_first_run_and_first() -> None:
    took = _runs(3, ordinary_places=1)
    assert took[0][0] == "q-old"
    assert len(took[0]) == PLACES_PER_RUN
    assert all("q-old" not in take for take in took[1:])
    assert all(lane.startswith("q-p0-") for take in took[1:] for lane in take)


def test_the_places_go_to_the_oldest_free_ordinary_lines_only() -> None:
    planted = _Queue()
    planted.load(
        _line("q-held", 1)
        + _line("q-second", 2)
        + _line("q-third", 3)
        + _line("q-p0", 4, P0)
    )
    plan = planted.plan("run-1", room=3, busy_tickets=("OMN-1",), ordinary_places=1)
    assert plan.take == ("q-second", "q-p0", "q-third")


def test_the_ordinary_places_never_pass_the_room() -> None:
    planted = _Queue()
    planted.load(_line("q-a", 1) + _line("q-b", 2) + _line("q-p0", 3, P0))
    plan = planted.plan("run-1", room=1, ordinary_places=2)
    assert plan.take == ("q-a",)
    assert [p.lane for p in plan.p0_unplaced] == ["q-p0"]


def test_one_line_per_ticket_stays_with_an_ordinary_place() -> None:
    planted = _Queue()
    planted.load(_line("q-a", 1) + _line("q-p0", 1, P0))
    plan = planted.plan("run-1", room=4, ordinary_places=1)
    assert plan.take == ("q-a",)
    row = planted.queue.row("q-p0")
    assert row is not None
    assert row["reason"] == HandlerQueuePlaces.held_ticket


@pytest.mark.parametrize("room", [0, 4])
def test_a_line_of_a_held_ticket_shows_its_reason_without_an_attempt(room: int) -> None:
    planted = _Queue()
    planted.load(_line("q-held", 7))
    planted.plan("run-1", room=room, busy_tickets=("OMN-7",))
    row = planted.queue.row("q-held")
    assert row is not None
    assert row["reason"] == HandlerQueuePlaces.held_ticket
    assert row["attempts"] == 0


def test_an_unchanged_reason_is_not_written_again() -> None:
    planted = _Queue()
    planted.load(_line("q-held", 7))
    planted.plan("run-1", busy_tickets=("OMN-7",))
    written = planted.version("q-held")
    planted.plan("run-2", busy_tickets=("OMN-7",))
    planted.plan("run-3", room=0, busy_tickets=("OMN-7",))
    assert planted.version("q-held") == written


def test_a_line_whose_pull_request_is_held_shows_its_reason() -> None:
    planted = _Queue()
    brief = "fix it\\nsecond-lane-pr=omnimarket#5\\nticket-criteria: OMN-9\\n> AC1: c -- falsifier: f\\nproves: AC1"
    planted.load(f"q-pr\tOMN-9\tomnimarket\tlab\tomnimarket#5\t{brief}\tsonnet\n")
    plan = planted.plan("run-1", busy_prs=("omnimarket#5",))
    assert plan.take == ()
    row = planted.queue.row("q-pr")
    assert row is not None
    assert row["reason"] == HandlerQueuePlaces.held_pr


def test_a_reason_of_a_hold_that_ended_is_cleared_when_the_line_still_waits() -> None:
    planted = _Queue()
    planted.load(_line("q-held", 7))
    planted.plan("run-1", busy_tickets=("OMN-7",))
    planted.plan("run-2", room=0)
    row = planted.queue.row("q-held")
    assert row is not None
    assert row["reason"] == ""
    assert planted.plan("run-3").take == ("q-held",)


def test_the_count_is_read_from_the_stored_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "read_queue_limits",
        lambda *_a, **_k: ModelLaneQueueLimits(max_parallel=1, ordinary_places=2),
    )
    config = {"limits_overlay": "lane_queue_limits", "bounds": {}}
    merged = runtime_lane_queue_fill.with_store_limits(config, {})
    assert merged["bounds"]["ordinary_places"] == 2
    assert "ordinary_places" not in merged["lane_bounds"]
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "read_queue_limits",
        lambda *_a, **_k: ModelLaneQueueLimits(max_parallel=1),
    )
    unset = runtime_lane_queue_fill.with_store_limits(config, {})
    assert "ordinary_places" not in unset["bounds"]
