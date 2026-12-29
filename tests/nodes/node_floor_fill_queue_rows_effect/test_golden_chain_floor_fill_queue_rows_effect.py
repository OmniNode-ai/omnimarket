# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-hosted queue rows node reads and conditionally writes the work queue's rows (OMN-25590)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelQueueRowWrite,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateRead,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_queue_rows_effect.handlers.handler_floor_fill_queue_rows import (
    HandlerFloorFillQueueRows,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

pytestmark = pytest.mark.unit


class _Container:
    """The one service the runtime registers for the node."""

    def __init__(self, store: object) -> None:
        self._store = store

    def get_service(self, key: type) -> object:
        assert key is ProtocolFloorStateStore
        return self._store


def _node(store: object) -> HandlerFloorFillQueueRows:
    return HandlerFloorFillQueueRows(cast("ModelONEXContainer", _Container(store)))


def _write(key: str, expected: int, payload: str) -> ModelFloorFillQueueRowsRequest:
    return ModelFloorFillQueueRowsRequest(
        request_id=uuid.uuid4(),
        write=ModelQueueRowWrite(
            key=key,
            expected_version=expected,
            new_version=expected + 1,
            payload=payload,
        ),
    )


def test_a_written_row_is_read_back_by_the_queue_and_by_the_node() -> None:
    store = InMemoryFloorStateStore()
    node = _node(store)
    assert node.handle(_write("workqueue:index", 0, '["q-bus"]')).written == 1
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    assert queue.pending() == ("q-bus",)
    answer = node.handle(
        ModelFloorFillQueueRowsRequest(
            request_id=uuid.uuid4(),
            read_keys=("workqueue:index", "workqueue:document:absent"),
        )
    )
    assert [(row.key, row.version) for row in answer.rows] == [("workqueue:index", 1)]


def test_a_write_on_a_stale_version_stores_nothing() -> None:
    store = InMemoryFloorStateStore()
    node = _node(store)
    assert node.handle(_write("workqueue:index", 0, '["a"]')).written == 1
    assert node.handle(_write("workqueue:index", 0, '["b"]')).written == 0
    assert store.load("workqueue:index").payload == '["a"]'


def test_a_key_outside_the_work_queue_is_refused() -> None:
    with pytest.raises(ValueError, match="every key starts with workqueue:"):
        ModelFloorFillQueueRowsRequest(
            request_id=uuid.uuid4(), read_keys=("another-row",)
        )


def test_an_unreadable_store_answers_its_refusal_and_no_row() -> None:
    class _Unreadable:
        def load(self, key: str) -> ModelStateRead:
            raise FloorFillUnreadableError("store-unreachable:probe")

    answer = _node(_Unreadable()).handle(
        ModelFloorFillQueueRowsRequest(
            request_id=uuid.uuid4(), read_keys=("workqueue:index",)
        )
    )
    assert answer.error == "store-unreachable:probe"
    assert answer.rows == ()
