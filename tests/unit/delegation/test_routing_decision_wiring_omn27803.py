# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27803 AC1 and AC3: the dispatcher the engine runs addresses a tenant-machine model, and takes each decision once."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast
from unittest.mock import MagicMock
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus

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
from omnimarket.nodes.node_gateway_batch_pull_effect.user_runtime_models import (
    UserRuntimeModels,
)

from ._dispatch_engine_spy import RecordingDispatchEngine

_TASK_TYPE: Literal["test"] = "test"


class _Directory:
    def __init__(self, held: set[tuple[str, str]]) -> None:
        self._held = held

    async def holds(self, tenant_id: str, runtime_id: str) -> bool:
        return (tenant_id, runtime_id) in self._held


def _user_runtimes() -> UserRuntimeModels:
    return UserRuntimeModels(
        _Directory({("tenant-a", "machine-1"), ("tenant-a", "machine-2")}),
        {
            "tenant-a": {
                "machine-1": frozenset({"model-one"}),
                "machine-2": frozenset({"model-two"}),
            }
        },
    )


def _decision(cid: object, model: str) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=cid,  # type: ignore[arg-type]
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


async def _wire(
    bus: EventBusInmemory,
) -> tuple[RecordingDispatchEngine, HandlerDelegationWorkflow]:
    engine = RecordingDispatchEngine()
    await wire_delegation_dispatchers(
        MagicMock(),
        engine,
        event_bus=cast(ProtocolEventBus, bus),
        user_runtimes=_user_runtimes(),
    )
    return engine, get_shared_delegation_workflow_handler()


def _dispatchers_taking_routing_decision(
    engine: RecordingDispatchEngine,
) -> list[object]:
    return [
        c.kwargs["dispatcher"]
        for c in engine.dispatcher_calls
        if "ModelRoutingDecision" in c.kwargs["message_types"]
        or "omnibase-infra.routing-decision" in c.kwargs["message_types"]
    ]


async def _run_engine_dispatcher(model: str) -> EventBusInmemory:
    bus = EventBusInmemory()
    await bus.start()
    engine, handler = await _wire(bus)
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
    (dispatcher,) = _dispatchers_taking_routing_decision(engine)
    await dispatcher(  # type: ignore[operator]
        ModelEventEnvelope(
            envelope_id=uuid4(),
            payload=_decision(cid, model),
            correlation_id=cid,
            envelope_timestamp=datetime.now(UTC),
        ),
        MagicMock(),
    )
    return bus


@pytest.mark.unit
async def test_user_runtime_models_wired_addresses_a_tenant_machine_model() -> None:
    bus = await _run_engine_dispatcher("model-two")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
    assert held[0].headers.destination == "machine-2"


@pytest.mark.unit
async def test_user_runtime_models_wired_leaves_a_cloud_model_unaddressed() -> None:
    bus = await _run_engine_dispatcher("cloud-model")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
    assert held[0].headers.destination is None


@pytest.mark.unit
async def test_routing_decision_published_once_by_exactly_one_dispatcher() -> None:
    engine = RecordingDispatchEngine()
    await wire_delegation_dispatchers(MagicMock(), engine)

    assert len(_dispatchers_taking_routing_decision(engine)) == 1
    routing_routes = [
        c.args[0] if c.args else c.kwargs["route"] for c in engine.route_calls
    ]
    handler_ids = [
        r.handler_id
        for r in routing_routes
        if r.message_type == "omnibase-infra.routing-decision"
    ]
    registered = {
        c.kwargs["dispatcher_id"]
        for c in engine.dispatcher_calls
        if "omnibase-infra.routing-decision" in c.kwargs["message_types"]
    }
    assert len(handler_ids) == 1
    assert set(handler_ids) == registered


@pytest.mark.unit
async def test_routing_decision_published_once_one_request_on_the_bus() -> None:
    bus = await _run_engine_dispatcher("cloud-model")

    held = await bus.get_event_history(100, TOPIC_ID_INFERENCE_REQUEST)

    assert len(held) == 1
