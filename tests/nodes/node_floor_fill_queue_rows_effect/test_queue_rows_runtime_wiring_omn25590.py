# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25590: the queue rows contract, wired by the runtime, answers one command once.

The contract is wired with the runtime's own auto-wiring on an in-memory bus, and the host's sender talks to it over
that bus. The sender runs where the queue load runs, never inside the runtime.
"""

from __future__ import annotations

import contextlib
import functools
import json
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import (
    discover_contracts_from_paths,
)
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.handlers.overlay_store import bus_opener, declared_source
from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelFloorFillQueueRowsResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_queue_rows_effect.handlers import (
    handler_floor_fill_queue_rows as node_module,
)
from omnimarket.nodes.node_floor_fill_queue_rows_effect.handlers import (
    handler_floor_fill_queue_rows_send as sender_module,
)

pytestmark = pytest.mark.unit

_NODE = "node_floor_fill_queue_rows_effect"
_CONTRACT = Path(node_module.__file__).parents[1] / "contract.yaml"
_DSN_ENV = "EXAMPLE_FLOOR_FILL_DSN"
_COMMAND = "onex.cmd.omnimarket.floor-fill-queue-rows.v1"
_COMPLETED = "onex.evt.omnimarket.floor-fill-queue-rows-completed.v1"
_FAILED = "onex.evt.omnimarket.floor-fill-queue-rows-failed.v1"


class _SettingsStore:
    def __init__(self, records: dict[str, object]) -> None:
        self.records = records

    async def read_current(self, overlay_id: str) -> dict[str, object]:
        return {"document": self.records[overlay_id]}


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The real contract wired by the runtime, and a count of what crossed the bus."""
    example = Path(node_module.__file__).parents[2] / "node_floor_fill_orchestrator"
    settings = _SettingsStore(
        {
            "node_floor_fill_orchestrator": yaml.safe_load(
                (example / "overlay.example.yaml").read_text("utf-8")
            ),
            _NODE: {"answer_timeout_seconds": 2.0},
        }
    )
    sources: list[str] = []

    def resolve(overlay_id: str, *_a: object) -> tuple[_SettingsStore, bool]:
        sources.append(overlay_id)
        return settings, False

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", resolve)
    # A marker, not a connection string.
    monkeypatch.setenv(_DSN_ENV, "synthetic-store-marker")
    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    store = InMemoryFloorStateStore()
    monkeypatch.setattr(node_module, "build_live_store", lambda *_a, **_k: store)

    calls: Counter[str] = Counter()
    messages: Counter[str] = Counter()
    failures: list[dict[str, Any]] = []

    def counted(name: str, handle: Callable[..., Any]) -> Callable[..., Any]:
        # ``wraps`` keeps the annotations the runtime reads the request model from.
        @functools.wraps(handle)
        def wrapper(self: object, request: Any) -> Any:
            calls[name] += 1
            # A sender the runtime dispatches sends without end; the second call stops it.
            if calls[name] > 1:
                raise RuntimeError(f"{name} called more than once for one command")
            return handle(self, request)

        return wrapper

    monkeypatch.setattr(
        node_module.HandlerFloorFillQueueRows,
        "handle",
        counted("node", node_module.HandlerFloorFillQueueRows.handle),
    )
    monkeypatch.setattr(
        sender_module.HandlerFloorFillQueueRowsSend,
        "handle",
        counted("sender", sender_module.HandlerFloorFillQueueRowsSend.handle),
    )

    @contextlib.asynccontextmanager
    async def opened(
        bus: str, lane: str, kafka_bootstrap: None, root: Path | None
    ) -> AsyncIterator[EventBusInmemory]:
        inmemory = EventBusInmemory(environment="omn25590", group="omn25590")
        await inmemory.start()

        def watcher(topic: str) -> Callable[[Any], Any]:
            async def seen(message: Any) -> None:
                messages[topic] += 1
                if topic == _FAILED:
                    failures.append(json.loads(message.value)["payload"])

            return seen

        for topic in (_COMMAND, _COMPLETED, _FAILED):
            await inmemory.subscribe(
                topic, on_message=watcher(topic), group_id=f"watch.{topic}"
            )
        manifest = discover_contracts_from_paths([_CONTRACT])
        assert not manifest.errors, manifest.errors
        engine = MessageDispatchEngine()
        report = await wire_from_manifest(
            ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
            engine,
            event_bus=inmemory,
            environment="local",
        )
        assert (report.total_wired, report.total_failed) == (1, 0)
        engine.freeze()
        try:
            yield inmemory
        finally:
            await inmemory.close()

    monkeypatch.setattr(bus_opener, "open_lab_run_bus", opened)
    return SimpleNamespace(
        calls=calls,
        messages=messages,
        failures=failures,
        store=store,
        settings=settings,
        sources=sources,
    )


def _send() -> ModelFloorFillQueueRowsResult:
    return sender_module.HandlerFloorFillQueueRowsSend().handle(
        ModelFloorFillQueueRowsRequest(
            request_id=uuid.uuid4(), read_keys=("workqueue:index",)
        )
    )


def test_one_command_is_sent_once_and_answered_once(
    runtime: SimpleNamespace,
) -> None:
    runtime.store.compare_and_set("workqueue:index", 0, 1, '["q-bus"]')

    answer = _send()

    assert answer.error == ""
    assert [row.payload for row in answer.rows] == ['["q-bus"]']
    assert runtime.messages == {_COMMAND: 1, _COMPLETED: 1}
    # One call by this host; the runtime ran the node once and the sender never.
    assert runtime.calls == {"sender": 1, "node": 1}
    # The sender finds its settings store by its own record, the node by the fill's.
    assert runtime.sources == [_NODE, "node_floor_fill_orchestrator"]


def test_a_node_crash_reaches_the_sender_and_not_its_time_limit(
    runtime: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_a: object, **_k: object) -> object:
        raise RuntimeError("synthetic handler crash")

    monkeypatch.setattr(node_module, "build_live_store", crash)
    runtime.settings.records[_NODE] = {"answer_timeout_seconds": 60.0}

    started = time.monotonic()
    answer = _send()

    assert time.monotonic() - started < 30.0

    assert answer.error.startswith("queue-rows-node-failed:")
    assert "synthetic handler crash" in answer.error
    assert answer.rows == ()
    assert runtime.messages == {_COMMAND: 1, _FAILED: 1}
    assert [f["failure_class"] for f in runtime.failures] == ["RuntimeError"]
    assert runtime.calls == {"sender": 1, "node": 1}
