# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-hosted queue rows node reads and conditionally writes the work queue's rows (OMN-25590)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelFloorFillQueueRowsSendSettings,
    ModelFloorFillStoreSection,
    ModelQueueRowWrite,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateRead,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_queue_rows_effect.handlers import (
    handler_floor_fill_queue_rows as handler_module,
)

pytestmark = pytest.mark.unit


_DSN_ENV = "EXAMPLE_FLOOR_FILL_DSN"


class _SettingsStore:
    """The settings store the runtime reads, holding the fill's record."""

    def __init__(self, document: object) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "node_floor_fill_orchestrator"
        return {"document": self._document}


def _settings(monkeypatch: pytest.MonkeyPatch, document: object) -> None:
    held = _SettingsStore(document)
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_or_lane_store",
        lambda *_a: (held, False),
    )


def _node(
    monkeypatch: pytest.MonkeyPatch, store: object
) -> handler_module.HandlerFloorFillQueueRows:
    example = Path(handler_module.__file__).parents[2] / "node_floor_fill_orchestrator"
    _settings(
        monkeypatch,
        yaml.safe_load((example / "overlay.example.yaml").read_text("utf-8")),
    )
    # A marker, not a connection string.
    monkeypatch.setenv(_DSN_ENV, "synthetic-store-marker")
    monkeypatch.setattr(handler_module, "build_live_store", lambda *_a, **_k: store)
    return handler_module.HandlerFloorFillQueueRows()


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


def _read_index() -> ModelFloorFillQueueRowsRequest:
    return ModelFloorFillQueueRowsRequest(
        request_id=uuid.uuid4(), read_keys=("workqueue:index",)
    )


def test_a_written_row_is_read_back_by_the_queue_and_by_the_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryFloorStateStore()
    node = _node(monkeypatch, store)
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


def test_a_write_on_a_stale_version_stores_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryFloorStateStore()
    node = _node(monkeypatch, store)
    assert node.handle(_write("workqueue:index", 0, '["a"]')).written == 1
    assert node.handle(_write("workqueue:index", 0, '["b"]')).written == 0
    assert store.load("workqueue:index").payload == '["a"]'


def test_a_key_outside_the_work_queue_is_refused() -> None:
    with pytest.raises(ValueError, match="every key starts with workqueue:"):
        ModelFloorFillQueueRowsRequest(
            request_id=uuid.uuid4(), read_keys=("another-row",)
        )


def test_an_unreadable_store_answers_its_refusal_and_no_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Unreadable:
        def load(self, key: str) -> ModelStateRead:
            raise FloorFillUnreadableError("store-unreachable:probe")

    answer = _node(monkeypatch, _Unreadable()).handle(_read_index())
    assert answer.error == "store-unreachable:probe"
    assert answer.rows == ()


def test_settings_that_do_not_load_refuse_the_request_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, {"floor_fill": {}})

    answer = handler_module.HandlerFloorFillQueueRows().handle(_read_index())

    assert answer.error.startswith("store-settings-unreadable:")
    assert answer.rows == ()


@pytest.mark.parametrize(
    "named",
    [
        {},
        {"read_keys": ()},
        {
            "read_keys": ("workqueue:index",),
            "write": ModelQueueRowWrite(
                key="workqueue:index", expected_version=0, new_version=1, payload="x"
            ),
        },
    ],
    ids=["neither", "no-keys", "both"],
)
def test_a_request_names_keys_to_read_or_one_row_to_write(
    named: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="name keys to read or one row to write"):
        ModelFloorFillQueueRowsRequest(request_id=uuid.uuid4(), **named)


@pytest.mark.parametrize(("expected", "new"), [(-1, 1), (0, 0)])
def test_a_version_out_of_range_is_refused(expected: int, new: int) -> None:
    with pytest.raises(ValueError, match="greater than or equal to"):
        ModelQueueRowWrite(
            key="workqueue:index",
            expected_version=expected,
            new_version=new,
            payload="x",
        )


@pytest.mark.parametrize(
    "field",
    [
        "store_dsn_env",
        "store_schema_name",
        "store_table_name",
        "store_connect_timeout_seconds",
    ],
)
def test_an_empty_store_field_is_refused(field: str) -> None:
    section: dict[str, object] = {
        "store_dsn_env": _DSN_ENV,
        "store_schema_name": "s",
        "store_table_name": "t",
        "store_connect_timeout_seconds": 1,
    }
    assert ModelFloorFillStoreSection.model_validate(section)
    section[field] = 0 if field == "store_connect_timeout_seconds" else ""

    with pytest.raises(ValueError, match=field):
        ModelFloorFillStoreSection.model_validate(section)


def test_a_time_limit_of_zero_is_refused() -> None:
    with pytest.raises(ValueError, match="greater than 0"):
        ModelFloorFillQueueRowsSendSettings(answer_timeout_seconds=0)


def test_a_blank_store_address_is_no_address(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryFloorStateStore()
    node = _node(monkeypatch, store)
    monkeypatch.setenv(_DSN_ENV, "   ")

    answer = node.handle(_write("workqueue:index", 0, '["a"]'))

    assert answer.error == f"store-dsn-unset:{_DSN_ENV}"
    assert answer.written == 0
    assert store.load("workqueue:index").payload is None
