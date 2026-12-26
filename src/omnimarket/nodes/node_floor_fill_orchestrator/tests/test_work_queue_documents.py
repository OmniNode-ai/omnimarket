# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared queue's documents and settlements (OMN-26962): no line lost on load, none started twice."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _queue() -> tuple[HandlerFloorFillWorkQueue, _Clock]:
    clock = _Clock()
    return (
        HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(), now=clock, lease_ttl_seconds=600
        ),
        clock,
    )


def test_every_loaded_document_reads_back_and_a_second_load_adds_none() -> None:
    queue, _ = _queue()
    documents = {f"lane-{n}": f"brief {n}\twith a tab" for n in range(25)}
    assert queue.enqueue_documents(documents) == 25
    assert queue.enqueue_documents(documents) == 0
    assert {key: queue.document(key) for key in queue.pending()} == documents


def test_a_load_that_stopped_before_the_index_is_completed_by_the_next_load() -> None:
    queue, _ = _queue()
    queue.put_document("lane-a", "brief")
    assert queue.pending() == ()
    assert queue.enqueue_documents({"lane-a": "brief"}) == 1
    assert queue.pending() == ("lane-a",)


def test_held_lines_are_stored_but_not_placeable_until_they_are_activated() -> None:
    queue, _ = _queue()
    queue.enqueue_documents(
        {"lane-a": "a", "lane-b": "b"},
        held=True,
        hold_reason="not yet",
        held_until=T0 + timedelta(days=1),
    )
    assert queue.pending() == ()
    assert not queue.lease("lane-a", "run-1")
    assert queue.counts() == {"held": 2}
    assert queue.activate(["lane-a"]) == 1
    assert queue.pending() == ("lane-a",)
    assert queue.activate() == 1
    assert queue.pending() == ("lane-a", "lane-b")


def test_a_started_line_is_marked_once_and_only_by_its_holder() -> None:
    queue, _ = _queue()
    queue.enqueue_documents({"lane-a": "a"})
    assert queue.lease("lane-a", "run-1")
    assert queue.held_by("run-1") == ("lane-a",)
    assert not queue.mark_started("lane-a", "run-2")
    assert queue.mark_started("lane-a", "run-1")
    assert not queue.mark_started("lane-a", "run-1")


def test_a_lapsed_lease_keeps_the_mark_that_its_line_was_started() -> None:
    """The next placer must learn that a start was attempted, or it could start the lane a second time."""
    queue, clock = _queue()
    queue.enqueue_documents({"lane-a": "a"})
    queue.lease("lane-a", "run-1")
    queue.mark_started("lane-a", "run-1")
    clock.now = T0 + timedelta(seconds=601)
    assert queue.lease("lane-a", "run-2")
    row = queue.row("lane-a")
    assert row is not None
    assert row["started_at"] == T0.isoformat()
    assert queue.clear_started("lane-a", "run-2")
    assert queue.mark_started("lane-a", "run-2")


def test_a_released_line_waits_its_delay_and_counts_its_attempt() -> None:
    queue, clock = _queue()
    queue.enqueue_documents({"lane-a": "a"})
    queue.lease("lane-a", "run-1")
    assert queue.release("lane-a", "run-1", "held-by-lane", delay_seconds=1800)
    assert not queue.lease("lane-a", "run-2")
    clock.now = T0 + timedelta(seconds=1801)
    assert queue.lease("lane-a", "run-2")
    assert queue.release("lane-a", "run-2", "no-host", counted=False)
    row = queue.row("lane-a")
    assert row is not None
    assert (row["attempts"], row["reason"]) == (1, "no-host")


def test_a_refused_line_is_named_and_never_leased_again() -> None:
    queue, _ = _queue()
    queue.enqueue_documents({"lane-a": "a"})
    queue.lease("lane-a", "run-1")
    assert queue.refuse("lane-a", "run-1", "mac-bound")
    assert queue.pending() == ()
    assert not queue.lease("lane-a", "run-2")
    assert queue.counts() == {"refused": 1}
    # Only a line named by hand comes back, once its cause is fixed.
    assert queue.activate() == 0
    assert queue.activate(["lane-a"]) == 1
    assert queue.lease("lane-a", "run-2")


def test_a_placed_line_whose_lane_never_started_is_reopened_once() -> None:
    queue, _ = _queue()
    queue.enqueue_documents({"lane-a": "a"})
    queue.lease("lane-a", "run-1")
    assert queue.complete("lane-a", "run-1")
    row = queue.row("lane-a")
    assert row is not None
    assert row["placed_at"] == T0.isoformat()
    assert queue.reopen("lane-a", "never-started")
    assert queue.pending() == ("lane-a",)
    reopened = queue.row("lane-a")
    assert reopened is not None
    assert reopened["restarts"] == 1
