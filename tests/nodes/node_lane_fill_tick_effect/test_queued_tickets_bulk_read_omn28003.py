# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC14 (OMN-28003): the queued-tickets part of a fill pass reads the queue's stored lines in bulk.

Measured 2026-12-26: the queue held 6,150 lines, 4,332 done and 1,808 refused, and the part read each line's document
with its own store read. It took 145 to 153 s, and the floor step ran out of time later in the same pass.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ModelStateRead,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_backfill import (
    _queued_tickets,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    SETTINGS_KEY,
    T0,
    _issue,
    _Lab,
)

pytestmark = pytest.mark.unit


class _CountingStore(InMemoryFloorStateStore):
    reads = 0

    def load(self, key: str) -> ModelStateRead:
        self.reads += 1
        return super().load(key)


class _BulkStore(_CountingStore):
    def load_many(self, keys: Sequence[str]) -> Mapping[str, ModelStateRead]:
        self.reads += 1
        found = {key: InMemoryFloorStateStore.load(self, key) for key in keys}
        return {key: read for key, read in found.items() if read.payload is not None}


def _queue(store: _CountingStore, closed: int) -> HandlerFloorFillWorkQueue:
    """``closed`` done and ``closed`` refused lines, one waiting, one held, one with no ticket cell, one bare key."""
    queue = HandlerFloorFillWorkQueue(
        store=store,
        now=lambda: datetime(2026, 12, 26, 18, 0, tzinfo=UTC),
        lease_ttl_seconds=600,
    )
    done = {f"d-{n}": f"d-{n}\tOMN-{1000 + n}\trepo" for n in range(closed)}
    refused = {f"r-{n}": f"r-{n}\tOMN-{5000 + n}\trepo" for n in range(closed)}
    queue.enqueue_documents(
        {**done, **refused, "w": "w\tOMN-7\trepo", "bare-cell": "no ticket cell"}
    )
    queue.enqueue_documents(
        {"h": "h\tOMN-8\trepo"},
        held=True,
        hold_reason="waits",
        held_until=datetime(2026, 12, 27, tzinfo=UTC),
    )
    queue.enqueue(["no-document"])
    for item in done:
        queue.lease(item, "run-1")
        queue.complete(item, "run-1")
    for item in refused:
        queue.lease(item, "run-1")
        queue.refuse(item, "run-1", "refused")
    store.reads = 0
    return queue


def _expected(closed: int) -> tuple[str, ...]:
    return tuple(
        sorted(
            {f"OMN-{base + n}" for base in (1000, 5000) for n in range(closed)}
            | {"OMN-7", "OMN-8"}
        )
    )


def test_the_count_of_store_reads_does_not_grow_with_closed_lines() -> None:
    counts = []
    for closed in (3, 300):
        store = _BulkStore()
        assert _queued_tickets(_queue(store, closed)) == _expected(closed)
        counts.append(store.reads)
    assert counts == [2, 2]  # the index, then the documents


def test_a_store_without_the_bulk_read_answers_the_same_tickets() -> None:
    assert _queued_tickets(_queue(_CountingStore(), 3)) == _expected(3)


def test_an_empty_queue_names_no_ticket() -> None:
    assert _queued_tickets(_queue_empty(_BulkStore())) == ()


def _queue_empty(store: _CountingStore) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store,
        now=lambda: datetime(2026, 12, 26, 18, 0, tzinfo=UTC),
        lease_ttl_seconds=600,
    )


class _CountingLab(_Lab):
    """A lab whose whole floor step runs over a counting bulk store holding ``closed`` done lines."""

    def __init__(self, tmp_path: Path, closed: int) -> None:
        super().__init__(tmp_path, [_issue(9001), _issue(9002)])
        settings = self.queue.document(SETTINGS_KEY) or ""
        store = _BulkStore()
        self.store = store
        self.queue = HandlerFloorFillWorkQueue(
            store=store, now=lambda: T0, lease_ttl_seconds=600
        )
        self.queue.put_document(SETTINGS_KEY, settings)
        self.queue.enqueue_documents(
            {f"d-{n}": f"d-{n}\tOMN-{1000 + n}\trepo" for n in range(closed)}
        )
        # Placed a day before the pass: a line placed just now is still in flight, and its document is read for that.
        past = HandlerFloorFillWorkQueue(
            store=store, now=lambda: T0 - timedelta(days=1), lease_ttl_seconds=600
        )
        for n in range(closed):
            past.lease(f"d-{n}", "run-1")
            past.complete(f"d-{n}", "run-1")
        store.reads = 0


def test_the_whole_floor_step_reads_no_more_with_more_closed_lines(
    tmp_path: Path,
) -> None:
    counts = []
    for closed in (3, 300):
        path = tmp_path / str(closed)
        path.mkdir()
        lab = _CountingLab(path, closed)
        assert lab.run() == 0
        assert lab.lanes()[closed:] == ["q-sprint-omn-9001", "q-sprint-omn-9002"]
        counts.append(lab.store.reads)
    assert counts[0] == counts[1]
