# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2 of OMN-20539: the serve acknowledges a row's events before it publishes the receipt.

The real append host, handler and row-event sink, on an in-memory database and an in-memory bus whose
publishes are recorded and can be refused.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.errors import ProjectionNotMaterializedError
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_work_ledger_append_effect import serve_ledger
from omnimarket.nodes.node_work_ledger_append_effect.adapters.in_memory_bus_ledger import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_publish import (
    BusAcceptedSink,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendHost

pytestmark = pytest.mark.unit

WRITER = "developer"
ROW_TOPICS = {
    "onex.evt.omnimarket.work-ledger-status.v1",
    "onex.evt.omnimarket.work-ledger-row-accepted.v1",
}


class _Bus(EventBusInmemory):
    def __init__(self) -> None:
        super().__init__(environment="local", group="ledger-ack-test")
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.refused_topics: set[str] = set()

    async def publish(
        self, topic: str, key: Any, value: bytes, *a: Any, **k: Any
    ) -> Any:
        # The broker's answer arrives after a turn of the loop, as a real acknowledgement does.
        await asyncio.sleep(0.01)
        if topic in self.refused_topics:
            raise ConnectionError(f"no acknowledgement for {topic}")
        self.published.append((topic, json.loads(value)))
        return await super().publish(topic, key, value, *a, **k)


def _request() -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-20539 | req={request_id} | probe",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


def _message(request: ModelWorkLedgerAppendRequest) -> Any:
    command = {"envelope_id": str(uuid4()), "payload": request.model_dump(mode="json")}
    return SimpleNamespace(value=json.dumps(command).encode())


def _serve(
    scenario: Callable[
        [_Bus, InMemoryBusLedgerStore, Callable[..., Awaitable[None]]], Awaitable[None]
    ],
) -> None:
    async def run() -> None:
        bus, table = _Bus(), InMemoryBusLedgerStore()
        await bus.start()
        handler = database_serve_handler("a", (WRITER,), "operator")
        handler.bind_bus(
            table,
            InMemoryBusLedgerJudge(),
            BusAcceptedSink(bus, asyncio.get_running_loop(), ack_timeout_s=5),
        )
        host = WorkLedgerAppendHost(bus, handler, writer_principals=(WRITER,))
        await host.start()

        async def deliver(request: ModelWorkLedgerAppendRequest) -> None:
            await host._enqueue(_message(request), writer_principal=WRITER)

        try:
            await scenario(bus, table, deliver)
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(run())


def _topics(bus: _Bus) -> list[str]:
    return [topic for topic, _ in bus.published]


def test_emit_before_receipt_row_events_are_acknowledged_first() -> None:
    async def scenario(bus: _Bus, table: Any, deliver: Any) -> None:
        await deliver(_request())
        topics = _topics(bus)
        receipt_at = next(i for i, t in enumerate(topics) if "append-completed" in t)
        assert set(topics[:receipt_at]) == ROW_TOPICS
        assert {body["ledger_seq"] for t, body in bus.published if t in ROW_TOPICS} == {
            1
        }

    _serve(scenario)


@pytest.mark.parametrize("refused", sorted(ROW_TOPICS))
def test_emit_before_receipt_no_receipt_and_no_offset_commit_without_the_ack(
    refused: str,
) -> None:
    async def scenario(bus: _Bus, table: Any, deliver: Any) -> None:
        bus.refused_topics = {refused}
        with pytest.raises(ProjectionNotMaterializedError):
            await deliver(_request())
        assert table.head == 1
        assert not [t for t in _topics(bus) if t not in ROW_TOPICS]

    _serve(scenario)


def test_redelivery_reemits_the_same_sequence_and_answers_duplicate() -> None:
    async def scenario(bus: _Bus, table: Any, deliver: Any) -> None:
        first, request = _request(), _request()
        await deliver(first)
        bus.refused_topics = set(ROW_TOPICS)
        with pytest.raises(ProjectionNotMaterializedError):
            await deliver(request)
        bus.refused_topics = set()
        bus.published.clear()

        await deliver(request)
        await deliver(request)

        rows = [body for t, body in bus.published if t in ROW_TOPICS]
        assert [body["ledger_seq"] for body in rows] == [2, 2, 2, 2]
        receipts = [body for t, body in bus.published if "append-completed" in t]
        assert [r["payload"]["status"] for r in receipts] == ["duplicate", "duplicate"]
        assert [r["payload"]["ledger_seq"] for r in receipts] == [2, 2]
        assert table.head == 2

    _serve(scenario)


class _StopServeError(Exception):
    """Ends the serve once the follower has been built."""


def test_emit_before_receipt_is_wired_into_the_serve_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sinks: list[object] = []

    class _Follower:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            sinks.append(kwargs.get("accepted_sink"))
            raise _StopServeError

    async def no_overlay(*args: Any) -> None:
        return None

    @contextlib.asynccontextmanager
    async def open_bus() -> Any:
        yield _Bus()

    monkeypatch.setattr(serve_ledger, "ServeModeFollower", _Follower)
    monkeypatch.setattr(serve_ledger, "follow_overlay_writers", no_overlay)
    monkeypatch.setattr(serve_ledger, "default_state_dir", lambda: tmp_path)
    monkeypatch.setattr(serve_ledger, "take_serve_lock", lambda _path: None)

    with pytest.raises(_StopServeError):
        serve_ledger.serve_ledger(
            open_bus=open_bus,
            bus_lane="dev",
            host_name="a",
            ledger=None,
            append_command=None,
            database_only=True,
            writer_principal=(WRITER,),
            operator_principal=None,
            operator_capture=False,
        )

    assert [type(sink) for sink in sinks] == [BusAcceptedSink]
