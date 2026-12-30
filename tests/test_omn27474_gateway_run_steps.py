# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC28 (G4): a run that enters through the gateway publishes its steps.

MEASURED CAUSE (the cloud dev deployment, 2026-12-20T01:22Z). A cloud run submitted
through the gateway (workflow b9f8350c-f60e-4106-9563-7285156fe49e) completed, yet
``onex.evt.omnimarket.delegation-run-step.v1`` stayed at offsets 103..103 while
``delegation-completed.v1`` moved, and ``run_trace`` recorded 0 inserts. The
run-trace writer was up and subscribed. Only the client's runtime port
(``port_runtime_delegation_dispatch._publish_run_steps``, OMN-19972) numbers a
run's steps, after it receives the terminal; the gateway waits for the same
terminal and numbers nothing. So every gateway run reaches the dashboard with no
steps.

THE FIX IS AT THE ORCHESTRATOR. Whichever dispatcher publishes a delegation
terminal also publishes the run's steps, numbered from that terminal by the same
code the client uses, under the delegation's recorded tenant.

Failure modes, each with the test that catches it:

F1 a completed gateway run publishes no steps, or steps the writer cannot read
   -> test_a_completed_gateway_run_publishes_its_numbered_steps
F2 a failed run's steps do not end on the failed terminal
   -> test_a_failed_gateway_run_ends_its_steps_on_the_failed_terminal
F3 the orchestrator numbers a run differently from the client, so one run has
   two disagreeing step lists -> test_the_steps_match_what_the_client_numbers_from_the_same_terminal
F4 a run with no recorded tenant writes steps under an invented tenant
   -> test_a_run_with_no_tenant_publishes_no_steps_but_still_its_terminal
F5 a step the bus refuses fails the terminal dispatch
   -> test_a_refused_step_does_not_stop_the_terminal
F6 with no bus wired, the steps are dropped or have no declared topic for the
   runtime to route them by -> test_without_a_bus_the_steps_return_to_the_runtime_with_a_declared_topic
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from pydantic import BaseModel

from omnimarket.models.model_delegation_run_step import ModelDelegationRunStep
from omnimarket.nodes.node_delegate_skill_orchestrator.run_step_recorder import (
    RunStepRecorder,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    BufferedRunStepPublisher,
    flatten_terminal_payload,
    record_bus_run,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_COMPLETED,
    TOPIC_ID_DELEGATION_FAILED,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_delegation_workflow import (
    DispatcherDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_quality_gate_result import (
    DispatcherQualityGateResult,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_projection_run_trace.handlers.handler_projection_run_trace import (
    HandlerProjectionRunTrace,
)

_NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
_TENANT = "91c74442-1233-4c97-b191-911a10346fdf"
_ENDPOINT = "http://delegation-llm.test:8000"
_MODEL = "model-under-test"


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load(
        (_NODES / node / "contract.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(loaded, dict), node
    return loaded


def _run_step_topic() -> str:
    """The topic the run-trace WRITER consumes, read from its own contract."""
    topics = _contract("node_projection_run_trace")["event_bus"]["subscribe_topics"]
    matches = [t for t in topics if t.endswith("delegation-run-step.v1")]
    assert len(matches) == 1, topics
    return str(matches[0])


class _Bus:
    """A bus that records every envelope and can refuse one topic."""

    def __init__(self, refuse: str | None = None) -> None:
        self.mock = MagicMock(spec=ProtocolEventBus)
        self.mock.publish_envelope = AsyncMock(side_effect=self._publish)
        self.sent: list[tuple[str, ModelEventEnvelope[object]]] = []
        self._refuse = refuse

    async def _publish(self, envelope: ModelEventEnvelope[object], topic: str) -> None:
        if topic == self._refuse:
            raise ConnectionError(f"broker refused {topic}")
        self.sent.append((topic, envelope))

    def on(self, topic: str) -> list[ModelEventEnvelope[object]]:
        return [env for t, env in self.sent if t == topic]


def _envelope(payload: object, correlation_id: UUID) -> ModelEventEnvelope[object]:
    """The gateway's shape: tenant in the payload, none on the envelope."""
    return ModelEventEnvelope(
        envelope_id=uuid4(),
        payload=payload,
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
    )


async def _run_to_terminal(
    bus: _Bus | None, *, tenant_id: str | None, passed: bool
) -> tuple[HandlerDelegationWorkflow, UUID, ModelDispatchResult]:
    """Drive the real dispatchers from the gateway's request to the terminal."""
    handler = HandlerDelegationWorkflow()
    wired = bus.mock if bus is not None else None
    dispatcher = DispatcherDelegationWorkflow(handler, event_bus=wired)
    correlation_id = uuid4()
    await dispatcher.handle(
        _envelope(
            ModelDelegationRequest(
                prompt="Summarise the deploy",
                task_type="summarization",
                correlation_id=correlation_id,
                emitted_at=datetime.now(UTC),
                tenant_id=tenant_id,
            ),
            correlation_id,
        )
    )
    await dispatcher.handle(
        _envelope(
            ModelRoutingDecision(
                correlation_id=correlation_id,
                task_type="summarization",
                selected_model=_MODEL,
                selected_backend_id=uuid5(
                    NAMESPACE_DNS, f"omninode.ai/backends/{_MODEL}"
                ),
                endpoint_url=_ENDPOINT,
                cost_tier="low",
                max_context_tokens=65536,
                max_tokens=65536,
                system_prompt="You are an assistant.",
                rationale="OMN-27474 gateway run steps.",
            ),
            correlation_id,
        )
    )
    await dispatcher.handle(
        _envelope(
            ModelInferenceResponseData(
                correlation_id=correlation_id,
                content="### ANSWER\nThe deploy succeeded.",
                model_used=_MODEL,
                llm_call_id="chatcmpl-omn27474",
                latency_ms=1490,
                prompt_tokens=120,
                completion_tokens=67,
                total_tokens=187,
            ),
            correlation_id,
        )
    )
    if bus is not None:
        bus.sent.clear()
    verdict = ModelQualityGateResult(
        correlation_id=correlation_id,
        passed=passed,
        quality_score=1.0 if passed else 0.1,
        failure_reasons=() if passed else ("answer too short",),
        fallback_recommended=False,
    )
    result = await DispatcherQualityGateResult(handler, event_bus=wired).handle(
        _envelope(verdict, correlation_id)
    )
    return handler, correlation_id, result


def _steps(bus: _Bus) -> list[ModelDelegationRunStep]:
    return [
        ModelDelegationRunStep.model_validate(
            env.payload.model_dump(mode="json")
            if hasattr(env.payload, "model_dump")
            else env.payload
        )
        for env in bus.on(_run_step_topic())
    ]


@pytest.mark.unit
@pytest.mark.asyncio
class TestGatewayRunSteps:
    async def test_a_completed_gateway_run_publishes_its_numbered_steps(self) -> None:
        bus = _Bus()
        _handler, correlation_id, result = await _run_to_terminal(
            bus, tenant_id=_TENANT, passed=True
        )
        assert result.status.value == "success"
        assert bus.on(TOPIC_ID_DELEGATION_COMPLETED), (
            "the terminal itself was not published"
        )
        steps = _steps(bus)
        assert steps, "a completed gateway run published no run steps"
        assert [s.step_sequence for s in steps] == list(range(1, len(steps) + 1))
        assert {s.correlation_id for s in steps} == {correlation_id}
        assert {s.tenant_id for s in steps} == {_TENANT}
        assert {env.tenant_id for env in bus.on(_run_step_topic())} == {_TENANT}
        kinds = [s.step_kind.value for s in steps]
        assert kinds[0] == "request", kinds
        assert kinds[-1] == "terminal", kinds
        assert {"routing_decision", "provider_call", "quality_gate"} <= set(kinds), (
            kinds
        )
        assert steps[-1].outcome.value == "succeeded"
        # The writer's own projection reads every published step.
        for step in steps:
            HandlerProjectionRunTrace().handle(step)

    async def test_a_failed_gateway_run_ends_its_steps_on_the_failed_terminal(
        self,
    ) -> None:
        bus = _Bus()
        _handler, _cid, result = await _run_to_terminal(
            bus, tenant_id=_TENANT, passed=False
        )
        assert result.status.value == "success"
        assert bus.on(TOPIC_ID_DELEGATION_FAILED), (
            "the failed terminal was not published"
        )
        steps = _steps(bus)
        assert steps, "a failed gateway run published no run steps"
        last = steps[-1]
        assert last.step_kind.value == "terminal"
        assert last.outcome.value == "failed"
        assert last.failing_step_sequence is not None
        failing = next(
            s for s in steps if s.step_sequence == last.failing_step_sequence
        )
        assert failing.step_kind.value == "quality_gate"
        assert failing.outcome.value == "failed"

    async def test_the_steps_match_what_the_client_numbers_from_the_same_terminal(
        self,
    ) -> None:
        bus = _Bus()
        handler, correlation_id, _ = await _run_to_terminal(
            bus, tenant_id=_TENANT, passed=True
        )
        terminal = bus.on(TOPIC_ID_DELEGATION_COMPLETED)[0].payload
        assert isinstance(terminal, BaseModel)
        flat = flatten_terminal_payload(terminal.model_dump(mode="json"))
        buffer = BufferedRunStepPublisher()
        workflow = handler.workflows[correlation_id]
        record_bus_run(
            RunStepRecorder(
                tenant_id=_TENANT,
                correlation_id=correlation_id,
                publisher=buffer,
                store=None,
                started_at=datetime.fromtimestamp(workflow.started_at_ns / 1e9, UTC),
            ),
            task_type="summarization",
            status="completed",
            flat=flat,
            started_at=datetime.fromtimestamp(workflow.started_at_ns / 1e9, UTC),
        )
        client = [
            ModelDelegationRunStep.model_validate(p.payload) for p in buffer.pending
        ]
        ours = _steps(bus)

        def shape(xs: list[ModelDelegationRunStep]) -> list[tuple[object, ...]]:
            return [
                (
                    s.step_sequence,
                    s.step_kind,
                    s.outcome,
                    s.backend_id,
                    s.model_id,
                    s.failure_cause,
                )
                for s in xs
            ]

        assert shape(ours) == shape(client)

    async def test_a_run_with_no_tenant_publishes_no_steps_but_still_its_terminal(
        self,
    ) -> None:
        bus = _Bus()
        _h, _c, result = await _run_to_terminal(bus, tenant_id=None, passed=True)
        assert result.status.value == "success"
        assert bus.on(TOPIC_ID_DELEGATION_COMPLETED)
        assert bus.on(_run_step_topic()) == []

    async def test_a_refused_step_does_not_stop_the_terminal(self) -> None:
        bus = _Bus(refuse=_run_step_topic())
        _h, _c, result = await _run_to_terminal(bus, tenant_id=_TENANT, passed=True)
        assert result.status.value == "success", result.error_message
        assert bus.on(TOPIC_ID_DELEGATION_COMPLETED)
        # The control: the same run on a bus that accepts the topic does publish steps.
        accepting = _Bus()
        await _run_to_terminal(accepting, tenant_id=_TENANT, passed=True)
        assert accepting.on(_run_step_topic())

    async def test_without_a_bus_the_steps_return_to_the_runtime_with_a_declared_topic(
        self,
    ) -> None:
        _h, correlation_id, result = await _run_to_terminal(
            None, tenant_id=_TENANT, passed=True
        )
        returned = [
            e for e in result.output_events if isinstance(e, ModelDelegationRunStep)
        ]
        assert returned, [type(e).__name__ for e in result.output_events]
        assert {s.correlation_id for s in returned} == {correlation_id}
        contract = _contract("node_delegation_orchestrator")
        bus_block = contract["event_bus"]
        assert _run_step_topic() in bus_block["publish_topics"]
        declared = {
            row["event_type"]: row["topic"] for row in contract["published_events"]
        }
        assert declared.get("DelegationRunStep") == _run_step_topic()
