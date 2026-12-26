# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket read or search answers while a write is in flight in the node (OMN-25856).

One lock covered every operation, so a read waited for whatever write was running. A Done write
runs the evidence verifier inside its own call, and the verifier reads that same ticket through
this handler: the read waited for the write and the write waited for the read, and the Done write
was refused.

The bus test runs the real contract through the runtime's wiring on the in-memory bus. That bus
delivers on the publisher's task, so two commands are in flight at once. The Kafka consumer
dispatches one record of a topic at a time unless the node declares otherwise, so none of these
tests says that a read published behind a running write on the live topic is delivered.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers import (
    handler_linear_ticket_write,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"
)
# How long a step may take before the test calls it stuck. Nothing here waits on I/O.
_STUCK_AFTER_S = 5.0

_READS: dict[EnumTicketOperation, dict[str, Any]] = {
    EnumTicketOperation.READ: {"ticket_id": "OMN-1"},
    EnumTicketOperation.READ_BATCH: {"ticket_ids": ["OMN-1", "OMN-2"]},
    EnumTicketOperation.LIST_OPEN: {"project": "project-id"},
    EnumTicketOperation.SEARCH: {"query": "duplicate check"},
}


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


def _done(ticket_id: str = "OMN-1") -> ModelTicketWriteRequest:
    return _request(EnumTicketOperation.TRANSITION, ticket_id=ticket_id, state="Done")


def _answer(request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
    return ModelCreateTicketResult(
        operation=request.operation, status="created", ticket_id="OMN-1"
    )


class _HeldWrites:
    """A core whose writes stay inside ``handle`` until the test releases them."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Semaphore(0)
        self.writes: list[str] = []

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation not in _READS:
            self.writes.append(request.ticket_id)
            self.entered.release()
            assert self.release.wait(_STUCK_AFTER_S * 2)
        return _answer(request)


async def _entered(core: _HeldWrites) -> bool:
    return await asyncio.to_thread(core.entered.acquire, True, _STUCK_AFTER_S)


@pytest.mark.parametrize("operation", list(_READS), ids=lambda op: str(op.value))
async def test_a_read_answers_while_a_write_is_in_flight(
    operation: EnumTicketOperation,
) -> None:
    core = _HeldWrites()
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: core)
    write = asyncio.create_task(handler.handle(_done()))
    try:
        assert await _entered(core)
        read = await asyncio.wait_for(
            handler.handle(_request(operation, **_READS[operation])), _STUCK_AFTER_S
        )
        assert isinstance(read, ModelTicketWriteCompleted)
        assert not write.done()
    finally:
        core.release.set()
    assert isinstance(await write, ModelTicketWriteCompleted)


async def test_a_done_write_can_read_its_own_ticket_while_it_runs() -> None:
    """The measured fault: the verifier inside a Done write reads the ticket back."""
    loop = asyncio.get_running_loop()
    reads: list[object] = []

    class _Verifying:
        handler: HandlerLinearTicketWriteEffect

        def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
            if request.operation is EnumTicketOperation.TRANSITION:
                read = asyncio.run_coroutine_threadsafe(
                    self.handler.handle(
                        _request(EnumTicketOperation.READ, ticket_id=request.ticket_id)
                    ),
                    loop,
                )
                reads.append(read.result(timeout=_STUCK_AFTER_S))
            return _answer(request)

    core = _Verifying()
    core.handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: core)
    write = await core.handler.handle(_done())

    assert isinstance(write, ModelTicketWriteCompleted), write
    assert [type(read) for read in reads] == [ModelTicketWriteCompleted]


async def test_a_second_write_still_waits_for_the_first_while_reads_run() -> None:
    core = _HeldWrites()
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: core)
    first = asyncio.create_task(handler.handle(_done("OMN-1")))
    assert await _entered(core)
    second = asyncio.create_task(handler.handle(_done("OMN-2")))
    try:
        await asyncio.wait_for(
            handler.handle(_request(EnumTicketOperation.READ, ticket_id="OMN-1")),
            _STUCK_AFTER_S,
        )
        assert core.writes == ["OMN-1"]
        assert not second.done()
    finally:
        core.release.set()
    await asyncio.gather(first, second)
    assert core.writes == ["OMN-1", "OMN-2"]


async def test_over_the_bus_a_read_is_answered_while_a_done_write_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Command topic, wiring, dispatch, handler and terminal topic, with a write held open."""
    core = _HeldWrites()
    monkeypatch.setattr(
        handler_linear_ticket_write, "HandlerCreateTicket", lambda **_kwargs: core
    )
    manifest = discover_contracts_from_paths([_CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="ticket-read", group="ticket-read")
    await bus.start()
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    engine.freeze()

    async def call(request: ModelTicketWriteRequest) -> Any:
        return await ScmBusCaller(bus).call_topics(
            topics=load_ticket_topics(),
            request=request,
            correlation_id=request.correlation_id,
            timeout_s=_STUCK_AFTER_S * 3,
        )

    write = asyncio.create_task(call(_done()))
    try:
        assert await _entered(core)
        read = await asyncio.wait_for(
            call(_request(EnumTicketOperation.READ, ticket_id="OMN-1")),
            _STUCK_AFTER_S,
        )
        assert not read.failed, read.payload
        assert not write.done()
    finally:
        core.release.set()
    assert not (await write).failed
    await bus.close()
