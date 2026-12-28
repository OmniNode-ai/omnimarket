# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket read is answered while a Done check runs in the ticket node (OMN-27938 AC8).

The node has one command topic. A consumer whose node declares no
``consume_concurrency`` awaits each record inside its poll loop, so every read
waited for the Done write ahead of it, and a Done write runs its check inside
the call. These tests drive the real ``EventBusKafka`` consume loop, with a fake
broker consumer, at the bound the runtime loads from this node's contract.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from aiokafka.structs import TopicPartition
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import (
    ModelAutoWiringManifest,
    load_consume_concurrency,
)
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"
)
_TOPIC = "onex.cmd.omnimarket.linear-ticket-write-requested.v1"
_GROUP = "test.ticket-read-while-done-check"
# The criterion allows 30 s. Nothing here waits on I/O, so a read that is not
# queued behind the Done write answers far inside this.
_STUCK_AFTER_S = 5.0
_READS = {EnumTicketOperation.READ, EnumTicketOperation.READ_BATCH}


def _request(operation: EnumTicketOperation, **fields: Any) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": operation,
            "correlation_id": uuid4(),
            "idempotency_key": f"{operation.value}-{uuid4().hex}",
            "requested_by_lane": "lane-a",
            **fields,
        }
    )


def _done(ticket_id: str) -> ModelTicketWriteRequest:
    return _request(EnumTicketOperation.TRANSITION, ticket_id=ticket_id, state="Done")


def _comment(ticket_id: str) -> ModelTicketWriteRequest:
    return _request(EnumTicketOperation.COMMENT, ticket_id=ticket_id, body="note")


def _read(ticket_id: str) -> ModelTicketWriteRequest:
    return _request(EnumTicketOperation.READ, ticket_id=ticket_id)


class _Core:
    """The ticket gateway: a call for a held ticket stays inside until released."""

    def __init__(self, *held: str) -> None:
        self.release = {ticket: threading.Event() for ticket in held}
        self.started: list[tuple[str, str]] = []
        self.finished: list[tuple[str, str]] = []

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        call = (request.operation.value, request.ticket_id)
        self.started.append(call)
        if request.ticket_id in self.release:
            assert self.release[request.ticket_id].wait(_STUCK_AFTER_S * 3)
        self.finished.append(call)
        return ModelCreateTicketResult(
            operation=request.operation, status="created", ticket_id=request.ticket_id
        )

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()


class _Broker:
    """Stands in for ``AIOKafkaConsumer``: hands over the records one per poll."""

    def __init__(self, requests: list[ModelTicketWriteRequest]) -> None:
        self._records = [
            self._record(offset, request) for offset, request in enumerate(requests)
        ]
        # The loop reads each record's earlier delivery count from here.
        self._coordinator = AsyncMock()
        self._coordinator.fetch_committed_offsets.return_value = {}

    @staticmethod
    def _record(offset: int, request: ModelTicketWriteRequest) -> MagicMock:
        record = MagicMock()
        record.topic, record.partition, record.offset = _TOPIC, 0, offset
        record.key = str(offset).encode()
        record.value = request.model_dump_json().encode()
        record.headers = ()
        return record

    async def getmany(self, *_: Any, **__: Any) -> dict[TopicPartition, list[Any]]:
        if not self._records:
            await asyncio.sleep(0.01)
            return {}
        return {TopicPartition(_TOPIC, 0): [self._records.pop(0)]}

    def assignment(self) -> set[TopicPartition]:
        return set()

    def paused(self) -> set[TopicPartition]:
        return set()

    def pause(self, *_: Any) -> None: ...

    def seek(self, *_: Any) -> None: ...

    async def stop(self) -> None: ...


@asynccontextmanager
async def _consuming(
    core: _Core, requests: list[ModelTicketWriteRequest]
) -> AsyncIterator[None]:
    """The node's handler behind the real consume loop at the contract's bound."""
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: core)

    async def deliver(message: Any) -> None:
        await handler.handle(ModelTicketWriteRequest.model_validate_json(message.value))

    producer = AsyncMock()
    producer._closed = False
    with patch(
        "omnibase_infra.event_bus.event_bus_kafka.AIOKafkaProducer",
        return_value=producer,
    ):
        bus = EventBusKafka(
            config=ModelKafkaEventBusConfig(
                bootstrap_servers="localhost:9092",
                environment="dev",
                dead_letter_topic="dlq-events",
            )
        )
        await bus.start()
    bus._group_consumers[(_TOPIC, _GROUP)] = cast(Any, _Broker(requests))
    bus._subscribers[_TOPIC].append((_GROUP, "ticket-write", deliver))
    bus.declare_consume_concurrency(
        topic=_TOPIC,
        group_id=_GROUP,
        max_in_flight_records=load_consume_concurrency(_CONTRACT).max_in_flight_records,
    )
    loop_task = asyncio.create_task(bus._consume_loop(_TOPIC, _GROUP, uuid4()))
    try:
        yield
    finally:
        core.release_all()
        await asyncio.sleep(0.1)
        bus._shutdown = True
        await asyncio.wait_for(loop_task, _STUCK_AFTER_S * 3)
        await bus.close()


async def _until(condition: Any) -> bool:
    try:
        async with asyncio.timeout(_STUCK_AFTER_S):
            while not condition():
                await asyncio.sleep(0.01)
    except TimeoutError:
        return False
    return True


async def test_a_read_of_another_ticket_is_answered_during_the_done_check() -> None:
    core = _Core("OMN-1")
    async with _consuming(core, [_done("OMN-1"), _read("OMN-2")]):
        assert await _until(lambda: ("read", "OMN-2") in core.finished), core.started
        assert ("transition", "OMN-1") not in core.finished


async def test_a_read_is_answered_behind_writes_queued_on_the_done_check() -> None:
    """Done writes waiting for the one running hold places; a read still finds one."""
    queued = [_done(f"OMN-{number}") for number in range(2, 18)]
    core = _Core("OMN-1")
    async with _consuming(core, [_done("OMN-1"), *queued, _read("OMN-99")]):
        assert await _until(lambda: ("read", "OMN-99") in core.finished), core.started
        # Done writes stay one at a time: no second one started while the first ran.
        assert [call for call in core.started if call[0] != "read"] == [
            ("transition", "OMN-1")
        ]
    assert [call[1] for call in core.finished if call[0] != "read"] == [
        f"OMN-{number}" for number in range(1, 18)
    ]


async def test_a_write_does_not_finish_ahead_of_a_read_that_arrived_before_it() -> None:
    """The consumer commits no further than its oldest unfinished record.

    A write that finished behind a slow read would be handed over again after the
    process died, and the replay record that stops a second comment dies with it.
    """
    core = _Core("OMN-1")
    requests = [_read("OMN-1"), _comment("OMN-2"), _read("OMN-3")]
    async with _consuming(core, requests):
        assert await _until(lambda: ("read", "OMN-3") in core.finished), core.started
        assert ("comment", "OMN-2") not in core.started
    assert core.finished[-1] == ("comment", "OMN-2")


async def test_one_command_delivered_twice_writes_once() -> None:
    comment = _comment("OMN-2")
    redelivery = comment.model_copy(update={"correlation_id": uuid4()})
    core = _Core("OMN-1")
    async with _consuming(core, [_done("OMN-1"), comment, redelivery, _read("OMN-3")]):
        assert await _until(lambda: ("read", "OMN-3") in core.finished), core.started
    assert core.started.count(("comment", "OMN-2")) == 1


async def test_the_runtime_wiring_declares_the_contract_bound_on_the_topic() -> None:
    manifest = discover_contracts_from_paths([_CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="ticket-bound", group="ticket-bound")
    await bus.start()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        MessageDispatchEngine(),
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    bounds = {topic: bound for (topic, _), bound in bus._consume_concurrency.items()}
    assert bounds == {_TOPIC: 32}
    await bus.close()
