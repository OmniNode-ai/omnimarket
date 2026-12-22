# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue reads its rows in one round trip (OMN-28116).

Measured 2026-12-22: the live queue held 3,251 keys, 3,250 of them closed, and a fill pass read them a key at a time, a
connection each. It took 90 s of the 330 s a pass has to start its lanes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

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

pytestmark = pytest.mark.unit

KEYS = tuple(f"q-{n}" for n in range(300))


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


def _queue(store: _CountingStore) -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=store,
        now=lambda: datetime(2026, 12, 22, 12, 30, tzinfo=UTC),
        lease_ttl_seconds=600,
    )
    queue.enqueue(KEYS)
    queue.lease("q-1", "run-1")
    queue.complete("q-1", "run-1")
    queue.lease("q-2", "run-1")
    store.reads = 0
    return queue


def test_every_row_is_read_in_two_reads() -> None:
    store = _BulkStore()
    rows = _queue(store).rows()
    assert store.reads == 2  # the index, then the rows
    assert tuple(rows) == KEYS
    assert (rows["q-0"], rows["q-1"]["state"], rows["q-2"]["state"]) == (
        {},
        "done",
        "leased",
    )


def test_a_store_without_the_bulk_read_answers_the_same_rows() -> None:
    plain, bulk = _CountingStore(), _BulkStore()
    assert _queue(plain).rows() == _queue(bulk).rows()
    assert plain.reads == 1 + len(KEYS)


def test_the_table_store_reads_in_bulk() -> None:
    store = pytest.importorskip("omnimarket.handlers.floor_fill_state_store_postgres")
    assert callable(store.PostgresFloorStateStore.load_many)
