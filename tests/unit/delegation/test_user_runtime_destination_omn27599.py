# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A request routed to a model on the user's own runtime carries that runtime as its destination.

The in-memory bus stands in for the broker; the reader is the one the cloud pull door serves from.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus

from omnimarket.handlers.bus_record_reader_inmemory import (
    InmemoryBusRecordReader,
    ProtocolEventHistory,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_routing_decision import (
    DispatcherRoutingDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.handlers.handler_gateway_batch_pull import (
    addressed_to,
)

_TASK_TYPE: Literal["test"] = "test"
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


class _UserModelList:
    """The tenant's own model list: which of its runtimes serves which model."""

    def __init__(self, served: dict[tuple[str, str], str]) -> None:
        self._served = served

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        if tenant_id is None:
            return None
        return self._served.get((tenant_id, model))


async def _route(model: str, served: dict[tuple[str, str], str]) -> EventBusInmemory:
    bus = EventBusInmemory()
    await bus.start()
    handler = HandlerDelegationWorkflow()
    dispatcher = DispatcherRoutingDecision(
        handler,
        event_bus=cast(ProtocolEventBus, bus),
        user_runtimes=_UserModelList(served),
    )
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Write tests",
            task_type=_TASK_TYPE,
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            tenant_id="tenant-a",
        )
    )
    decision = ModelRoutingDecision(
        correlation_id=cid,
        task_type="test",
        selected_model=model,
        selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{model}"),
        endpoint_url="http://127.0.0.1:1/v1/chat/completions",
        cost_tier="low",
        max_context_tokens=65536,
        max_tokens=65536,
        system_prompt="You are an assistant.",
        rationale="Routing test.",
    )
    await dispatcher.handle(
        ModelEventEnvelope(
            envelope_id=uuid4(),
            payload=decision,
            correlation_id=cid,
            envelope_timestamp=datetime.now(UTC),
        )
    )
    return bus


@pytest.mark.unit
async def test_delegation_answered_by_own_machine_request_carries_destination() -> None:
    bus = await _route("my-local-model", {("tenant-a", "my-local-model"): "runtime-a"})

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
    assert held[0].headers.destination == "runtime-a"


@pytest.mark.unit
async def test_pull_reader_returns_the_request_for_that_runtime_only() -> None:
    bus = await _route("my-local-model", {("tenant-a", "my-local-model"): "runtime-a"})

    records = await InmemoryBusRecordReader(cast(ProtocolEventHistory, bus)).read_since(
        TOPIC_ID_INFERENCE_REQUEST, _EPOCH
    )

    assert [addressed_to(r, "runtime-a") for r in records] == [True]
    assert [addressed_to(r, "runtime-b") for r in records] == [False]


@pytest.mark.unit
async def test_a_model_off_the_users_list_carries_no_destination() -> None:
    bus = await _route("cloud-model", {("tenant-a", "my-local-model"): "runtime-a"})

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)
    records = await InmemoryBusRecordReader(cast(ProtocolEventHistory, bus)).read_since(
        TOPIC_ID_INFERENCE_REQUEST, _EPOCH
    )

    assert len(held) == 1
    assert held[0].headers.destination is None
    assert not any(addressed_to(r, "runtime-a") for r in records)
