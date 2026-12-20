# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dispatcher the engine runs addresses a request to the tenant machine that serves its model.

A real ``MessageDispatchEngine`` carries the routing decision; the in-memory bus stands in for the broker.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import MagicMock
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.wiring import (
    get_shared_delegation_workflow_handler,
    wire_delegation_dispatchers,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_models import (
    TenantRuntimeModels,
)

_ROUTING_TOPIC = "onex.evt.omnimarket.routing-decision.v1"


class _Directory:
    """A machine directory: the (tenant, machine) pairs held, each with the models its session event listed."""

    def __init__(self, held: dict[tuple[str, str], frozenset[str]]) -> None:
        self._held = held

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]:
        return frozenset(r for (t, r) in self._held if t == tenant_id)

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]:
        return self._held.get((tenant_id, runtime_id), frozenset())


async def _run(model: str) -> EventBusInmemory:
    bus = EventBusInmemory()
    await bus.start()
    engine = MessageDispatchEngine()
    models = TenantRuntimeModels(
        _Directory({("tenant-a", "machine-2"): frozenset({"my-local-model"})})
    )
    await wire_delegation_dispatchers(
        MagicMock(),
        engine,
        event_bus=cast(ProtocolEventBus, bus),
        user_runtimes=models,
    )
    engine.freeze()
    cid = uuid4()
    handler: HandlerDelegationWorkflow = get_shared_delegation_workflow_handler()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Write tests",
            task_type="test",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            tenant_id="tenant-a",
        )
    )
    await engine.dispatch(_ROUTING_TOPIC, _envelope(model, cid))
    return bus


def _envelope(model: str, cid: UUID) -> ModelEventEnvelope[object]:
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
    return ModelEventEnvelope(
        envelope_id=uuid4(),
        payload=decision,
        correlation_id=cid,
        event_type="omnibase-infra.routing-decision",
        envelope_timestamp=datetime.now(UTC),
    )


@pytest.mark.unit
async def test_user_runtime_models_wired_model_on_tenant_machine_is_addressed() -> None:
    bus = await _run("my-local-model")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
    assert held[0].headers.destination == "machine-2"


@pytest.mark.unit
async def test_user_runtime_models_wired_model_on_no_machine_is_unaddressed() -> None:
    bus = await _run("cloud-model")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
    assert held[0].headers.destination is None


@pytest.mark.unit
async def test_routing_decision_published_once_per_decision() -> None:
    bus = await _run("cloud-model")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1


@pytest.mark.unit
async def test_routing_decision_published_once_one_dispatcher_takes_it() -> None:
    from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_routing_decision import (
        DispatcherRoutingDecision,
    )

    from ._dispatch_engine_spy import RecordingDispatchEngine

    engine = RecordingDispatchEngine()
    await wire_delegation_dispatchers(MagicMock(), engine)

    takers = [
        c.kwargs["dispatcher"].__self__
        for c in engine.dispatcher_calls
        if "ModelRoutingDecision" in c.kwargs["message_types"]
    ]

    assert [type(t) for t in takers] == [DispatcherRoutingDecision]
