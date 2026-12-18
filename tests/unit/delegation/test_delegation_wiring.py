# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for delegation dispatcher and route wiring.

Verifies that wire_delegation_dispatchers() registers both dispatchers
and routes with the MessageDispatchEngine.

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.enums import EnumDispatchStatus

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_RESPONSE as TOPIC_DELEGATION_INFERENCE_RESPONSE,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_delegation_request import (
    DispatcherDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_delegation_workflow import (
    DispatcherDelegationWorkflow,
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
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.wiring import (
    ROUTE_ID_AGENT_TASK_LIFECYCLE,
    ROUTE_ID_DELEGATION_REQUEST,
    ROUTE_ID_INFERENCE_RESPONSE,
    ROUTE_ID_INVOCATION_COMMAND,
    ROUTE_ID_QUALITY_GATE_RESULT,
    get_shared_delegation_workflow_handler,
    wire_delegation_dispatchers,
    wire_delegation_handlers,
)
from omnimarket.nodes.node_delegation_orchestrator.wiring_routing_decision import (
    ROUTE_ID_ROUTING_DECISION,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

from ._dispatch_engine_spy import RecordingDispatchEngine

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ORCHESTRATOR_CONTRACT = (
    _REPO_ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_orchestrator"
    / "contract.yaml"
)


def _make_envelope(
    payload: object, correlation_id: object
) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope(
        envelope_id=uuid4(),
        payload=payload,
        correlation_id=correlation_id,  # type: ignore[arg-type]
        envelope_timestamp=datetime.now(UTC),
    )


def _make_request(correlation_id: object) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Run ticket-pipeline for OMN-11076",
        task_type="research",
        correlation_id=correlation_id,  # type: ignore[arg-type]
        max_tokens=1024,
        emitted_at=datetime.now(UTC),
    )


def _make_routing_decision(correlation_id: object) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=correlation_id,  # type: ignore[arg-type]
        task_type="research",
        selected_model="qwen3-coder-30b",
        selected_backend_id=uuid5(
            NAMESPACE_DNS, "omninode.ai/backends/qwen3-coder-30b"
        ),
        endpoint_url="https://delegation-llm.test:8000",
        cost_tier="low",
        max_context_tokens=65536,
        max_tokens=65536,  # OMN-13345: contract backend output ceiling
        system_prompt="You are a delegation test assistant.",
        rationale="Routing test.",
    )


@pytest.mark.unit
def test_contract_subscribes_to_inference_response_topic() -> None:
    """The event-bus contract must route LLM responses back into the workflow."""
    contract = yaml.safe_load(_ORCHESTRATOR_CONTRACT.read_text(encoding="utf-8"))

    assert (
        TOPIC_DELEGATION_INFERENCE_RESPONSE in contract["event_bus"]["subscribe_topics"]
    )


@pytest.fixture
def mock_container() -> MagicMock:
    """Create a mock container; dispatcher wiring takes the shared handler, not the container."""
    return MagicMock()


@pytest.fixture
def recording_engine() -> RecordingDispatchEngine:
    """Real MessageDispatchEngine subclass that records register_* calls."""
    return RecordingDispatchEngine()


@pytest.mark.unit
class TestWireDelegationDispatchers:
    """wire_delegation_dispatchers must register all delegation routes."""

    @pytest.mark.asyncio
    async def test_registers_dispatchers(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        result = await wire_delegation_dispatchers(mock_container, recording_engine)

        assert result["dispatchers"] == [
            "dispatcher.delegation.workflow.command",
            "dispatcher.delegation.workflow.event",
            "dispatcher.delegation.routing-decision",
        ]
        assert len(recording_engine.dispatcher_calls) == 3

    @pytest.mark.asyncio
    async def test_registers_routes(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        result = await wire_delegation_dispatchers(mock_container, recording_engine)

        assert len(result["routes"]) == 6
        assert len(recording_engine.route_calls) == 6

    @pytest.mark.asyncio
    async def test_route_ids_are_correct(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        result = await wire_delegation_dispatchers(mock_container, recording_engine)

        assert ROUTE_ID_DELEGATION_REQUEST in result["routes"]
        assert ROUTE_ID_INVOCATION_COMMAND in result["routes"]
        assert ROUTE_ID_ROUTING_DECISION in result["routes"]
        assert ROUTE_ID_INFERENCE_RESPONSE in result["routes"]
        assert ROUTE_ID_QUALITY_GATE_RESULT in result["routes"]
        assert ROUTE_ID_AGENT_TASK_LIFECYCLE in result["routes"]

    @pytest.mark.asyncio
    async def test_dispatcher_ids_are_correct(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        result = await wire_delegation_dispatchers(mock_container, recording_engine)

        assert result["dispatchers"] == [
            "dispatcher.delegation.workflow.command",
            "dispatcher.delegation.workflow.event",
            "dispatcher.delegation.routing-decision",
        ]

    @pytest.mark.asyncio
    async def test_status_is_success(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        result = await wire_delegation_dispatchers(mock_container, recording_engine)

        assert result["status"] == "success"

    @pytest.mark.asyncio
    async def test_routes_have_correct_model_types(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        from omnibase_core.models.dispatch.model_dispatch_route import (
            ModelDispatchRoute,
        )

        await wire_delegation_dispatchers(mock_container, recording_engine)

        for call in recording_engine.route_calls:
            route = call.args[0]
            assert isinstance(route, ModelDispatchRoute)

    @pytest.mark.asyncio
    async def test_wired_dispatchers_share_one_workflow_handler(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        await wire_delegation_dispatchers(mock_container, recording_engine)

        dispatcher_handlers = [
            call.kwargs["dispatcher"].__self__._handler
            for call in recording_engine.dispatcher_calls
        ]

        assert len(dispatcher_handlers) == 3
        assert len({id(handler) for handler in dispatcher_handlers}) == 1

    @pytest.mark.asyncio
    async def test_all_routes_point_to_canonical_workflow_dispatcher(
        self, mock_container: MagicMock, recording_engine: RecordingDispatchEngine
    ) -> None:
        await wire_delegation_dispatchers(mock_container, recording_engine)

        route_dispatcher_ids = {
            call.args[0].dispatcher_id for call in recording_engine.route_calls
        }

        assert route_dispatcher_ids == {
            "dispatcher.delegation.workflow.command",
            "dispatcher.delegation.workflow.event",
            "dispatcher.delegation.routing-decision",
        }
        registered_dispatchers = [
            call.kwargs["dispatcher"].__self__
            for call in recording_engine.dispatcher_calls
        ]
        assert all(
            isinstance(
                dispatcher, DispatcherDelegationWorkflow | DispatcherRoutingDecision
            )
            for dispatcher in registered_dispatchers
        )

    @pytest.mark.asyncio
    async def test_wire_handlers_registers_nothing_and_shared_handler_is_stable(
        self,
    ) -> None:
        """OMN-26336: boot wiring registers no service; the shared FSM is built on first use."""
        container = MagicMock()
        container.service_registry.register_instance = AsyncMock()

        first = await wire_delegation_handlers(container)
        second = await wire_delegation_handlers(container)

        assert first == second == {"services": [], "status": "success"}
        container.service_registry.register_instance.assert_not_awaited()
        assert (
            get_shared_delegation_workflow_handler()
            is get_shared_delegation_workflow_handler()
        )

    @pytest.mark.asyncio
    async def test_split_dispatcher_handler_instances_emit_inference_after_routing(
        self,
    ) -> None:
        request_handler = HandlerDelegationWorkflow()
        routing_handler = HandlerDelegationWorkflow()
        request_dispatcher = DispatcherDelegationRequest(request_handler)
        routing_dispatcher = DispatcherRoutingDecision(routing_handler)
        cid = uuid4()

        request_result = await request_dispatcher.handle(
            _make_envelope(_make_request(cid), cid)
        )
        routing_result = await routing_dispatcher.handle(
            _make_envelope(_make_routing_decision(cid), cid)
        )

        assert request_handler is not routing_handler
        assert request_result.status == EnumDispatchStatus.SUCCESS
        assert routing_result.status == EnumDispatchStatus.SUCCESS
        assert len(request_result.output_events) == 1
        assert isinstance(request_result.output_events[0], ModelRoutingIntent)
        assert len(routing_result.output_events) == 1
        assert isinstance(routing_result.output_events[0], ModelInferenceIntent)
        assert routing_result.output_events[0].correlation_id == cid
