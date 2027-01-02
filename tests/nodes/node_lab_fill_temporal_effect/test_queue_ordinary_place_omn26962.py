# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ordinary places share a pass with P0 work only on independent hosts. A held line says why."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)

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
        self.now = T0
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: self.now, lease_ttl_seconds=600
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
        pr_holders: dict[str, ModelPrHolder] | None = None,
        **bounds: Any,
    ) -> lane_queue.ModelLaneQueuePlan:
        return lane_queue.plan_tick(
            self.queue,
            placer=placer,
            room=room,
            claimed=set(),
            now=self.now,
            bounds=_bounds(**bounds),
            busy_tickets=busy_tickets,
            pr_holders=pr_holders,
            places=HandlerQueuePlaces(),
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


def test_one_ordinary_place_cannot_displace_an_eligible_p0() -> None:
    took = _runs(3, ordinary_places=1)
    assert took[0] == ("q-p0-0-0", "q-p0-0-1", "q-p0-0-2", "q-p0-0-3")
    assert all(len(take) == PLACES_PER_RUN for take in took)
    assert all("q-old" not in take for take in took)
    assert all(lane.startswith("q-p0-") for take in took for lane in take)


def test_the_places_go_to_the_oldest_free_ordinary_lines_only() -> None:
    planted = _Queue()
    planted.load(
        _line("q-held", 1)
        + _line("q-second", 2)
        + _line("q-third", 3)
        + _line("q-p0", 4, P0)
    )
    plan = planted.plan("run-1", room=3, busy_tickets=("OMN-1",), ordinary_places=1)
    assert plan.take == ("q-p0", "q-second", "q-third")


def test_the_ordinary_places_never_pass_the_room() -> None:
    planted = _Queue()
    planted.load(_line("q-a", 1) + _line("q-b", 2) + _line("q-p0", 3, P0))
    plan = planted.plan("run-1", room=1, ordinary_places=2)
    assert plan.take == ("q-p0",)
    assert plan.p0_unplaced == ()
    assert planted.queue.pending() == ("q-p0", "q-a", "q-b")
    assert planted.queue.row("q-a") is None


def test_one_line_per_ticket_stays_with_an_ordinary_place() -> None:
    planted = _Queue()
    planted.load(_line("q-a", 1) + _line("q-p0", 1, P0))
    plan = planted.plan("run-1", room=4, ordinary_places=1)
    assert plan.take == ("q-p0",)
    row = planted.queue.row("q-a")
    assert row is not None
    assert row["reason"] == f"{HandlerQueuePlaces.held_ticket}: held by q-p0"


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
    plan = planted.plan(
        "run-1", pr_holders={"omnimarket#5": ModelPrHolder(seconds=("q-live",))}
    )
    assert plan.take == ()
    row = planted.queue.row("q-pr")
    assert row is not None
    assert row["reason"] == f"{HandlerQueuePlaces.held_pr}: held by q-live"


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


def test_a_resumed_unstarted_lease_does_not_displace_a_new_p0() -> None:
    planted = _Queue()
    planted.load(_line("q-old", 1))
    assert planted.plan("run-1", room=1, ordinary_places=1).take == ("q-old",)
    planted.load(_line("q-top", 2, P0))
    retry = planted.plan("run-1", room=1, ordinary_places=1)
    assert retry.take == ("q-top",)
    assert (planted.queue.row("q-old") or {}).get("reason") == lane_queue.RUN_FULL
    assert planted.queue.held_by("run-1") == ("q-top",)
    assert (planted.queue.row("q-old") or {})["attempts"] == 0


@pytest.mark.parametrize(
    ("top", "ordinary", "places", "alongside"),
    [
        ("worker-a", "worker-b", 1, True),
        ("worker-a", "worker-b", 0, False),
        ("worker-a", "worker-a", 1, False),
        ("lab", "worker-b", 1, False),
        ("worker-a", "lab", 1, False),
    ],
)
def test_only_independent_pins_can_use_an_ordinary_place_alongside_p0(
    top: str, ordinary: str, places: int, alongside: bool
) -> None:
    planted = _Queue()
    planted.load(
        _line("q-old", 1).replace("\tlab\t", f"\t{ordinary}\t")
        + _line("q-next", 2).replace("\tlab\t", f"\t{ordinary}\t")
        + _line("q-top", 3, P0).replace("\tlab\t", f"\t{top}\t")
    )
    plan = planted.plan("run-1", room=3, ordinary_places=places)
    assert plan.take == ("q-top", "q-old", "q-next")
    assert plan.start_groups == (
        (("q-top", "q-old"), ("q-next",))
        if alongside
        else (("q-top",), ("q-old", "q-next"))
    )


def test_a_reservation_does_not_jump_an_older_peer_or_an_intervening_rank() -> None:
    planted = _Queue()
    planted.load(
        _line("q-top", 1, P0).replace("\tlab\t", "\tworker-a\t")
        + _line("q-first", 2).replace("\tlab\t", "\tworker-a\t")
        + _line("q-second", 3).replace("\tlab\t", "\tworker-b\t")
        + _line("q-one", 4, "\\npriority: P1").replace("\tlab\t", "\tworker-c\t")
    )
    plan = planted.plan("run-1", room=4, ordinary_places=2)
    assert plan.start_groups == (("q-top",), ("q-one",), ("q-first", "q-second"))


def test_a_started_lease_still_occupies_room_on_replan() -> None:
    planted = _Queue()
    planted.load(_line("q-old", 1))
    assert planted.plan("run-1", room=1).take == ("q-old",)
    assert planted.queue.mark_started("q-old", "run-1")
    planted.load(_line("q-top", 2, P0))
    retry = planted.plan("run-1", room=1)
    assert retry.take == ("q-old",)
    assert retry.unsettled == ()
    # A placement can begin after a planner reads the row but before it gives the reservation back.
    assert not HandlerQueuePlaces().admit(
        planted.queue,
        "run-1",
        "q-old",
        {},
        resumed=True,
        busy=False,
        by_pr=False,
        full_reason=lane_queue.RUN_FULL,
    )
    assert (planted.queue.row("q-old") or {}).get("started_at") == T0.isoformat()


def test_replan_selects_the_highest_ranked_unstarted_line_of_one_ticket() -> None:
    planted = _Queue()
    planted.load(_line("q-old", 1))
    assert planted.plan("run-1", room=2).take == ("q-old",)
    planted.load(_line("q-top", 1, P0))
    assert planted.plan("run-1", room=2).take == ("q-top",)
    assert (planted.queue.row("q-old") or {})[
        "reason"
    ] == f"{HandlerQueuePlaces.held_ticket}: held by q-top"
    assert planted.queue.held_by("run-1") == ("q-top",)
    assert (planted.queue.row("q-old") or {})["attempts"] == 0


def test_no_room_preserves_the_waiting_lines_existing_release_reason() -> None:
    planted = _Queue()
    planted.load(_line("q-top", 1, P0))
    assert planted.queue.lease("q-top", "run-1")
    assert planted.queue.release("q-top", "run-1", "full host", counted=False)
    before = planted.version("q-top")
    assert planted.plan("run-2", room=0).take == ()
    assert planted.version("q-top") == before
    assert (planted.queue.row("q-top") or {}).get("reason") == "full host"


def test_a_started_unranked_lease_does_not_start_ahead_of_a_new_p0() -> None:
    planted = _Queue()
    planted.load(_line("q-old", 1))
    assert planted.plan("run-1", room=2).take == ("q-old",)
    assert planted.queue.mark_started("q-old", "run-1")
    planted.load(_line("q-top", 2, P0))
    plan = planted.plan("run-1", room=2)
    assert plan.take == ("q-top", "q-old")
    assert plan.start_groups == (("q-top",), ("q-old",))


def test_a_started_lease_still_holds_its_ticket() -> None:
    planted = _Queue()
    planted.load(_line("q-old", 1))
    assert planted.plan("run-1", room=2).take == ("q-old",)
    assert planted.queue.mark_started("q-old", "run-1")
    # Renew past the 900 s settle time: the send no longer counts as a line in
    # flight, so only its own started reservation holds the ticket.
    for seconds in (500, 1000):
        planted.now = T0 + timedelta(seconds=seconds)
        assert planted.queue.renew("q-old", "run-1")
    planted.load(_line("q-top", 1, P0))
    assert planted.plan("run-1", room=2).take == ("q-old",)


def test_with_no_stored_count_no_ordinary_line_shares_the_p0_group() -> None:
    top = _line("q-top", 1, P0).replace("\tlab\t", "\tworker-a\t", 1)
    old = _line("q-old", 2).replace("\tlab\t", "\tworker-b\t", 1)
    planted = _Queue()
    planted.load(top + old)
    assert planted.plan("run-1", room=2).start_groups == (("q-top",), ("q-old",))
    fresh = _Queue()
    fresh.load(top + old)
    assert fresh.plan("run-1", room=2, ordinary_places=1).start_groups == (
        ("q-top", "q-old"),
    )
