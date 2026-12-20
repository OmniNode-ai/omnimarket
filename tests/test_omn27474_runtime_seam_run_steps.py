# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC28 at the runtime's own seam: a gateway run's steps reach the run-trace topic.

MEASURED CAUSE (the cloud dev deployment, 2026-12-20T07:34Z). With omnimarket#8319 deployed
(runtime sha256:5bfda7ce), a cloud run through the gateway (workflow
7c258091-f451-474c-8b1d-67edcfd78866) completed and its terminal was published, but the
run-step topic stayed at 103..103. The runtime never calls the orchestrator's dispatcher
classes, which is where #8319 added the steps: the contract's ``handler_routing`` sends every
delegation event straight to ``HandlerDelegationWorkflow.handle_async``, and the kernel's
contract-derived result applier publishes whatever that returns, routing each event by class
name through the contract's ``published_events``.

So these tests drive the same pieces the kernel wires: ``handle_async`` for every step of a
gateway run, then ``build_contract_result_applier`` over the orchestrator's contract with the
``load_published_events_map`` map, publishing onto an in-memory bus subscribed to the topic the
run-trace WRITER reads (from its own contract).

Failure modes, written before the change:
  R1 a completed run's terminal reaches the bus but its steps do not.
  R2 a failed run's steps do not end on its failed terminal.
  R3 the steps reach the bus without the run's tenant, so the writer drops them.
  R4 a run with no tenant publishes steps under no tenant (it must publish none, and
     still its terminal).
  R5 the dispatcher path (``handle`` / ``handle_gate_result``) also returns steps, so a
     dispatcher-driven runtime publishes each step twice.
  R6 a non-terminal step of the run (the routing decision) publishes steps early.
  R7 the run-step module cannot be imported before the dispatcher package. The runtime
     never imports the dispatchers, so handle_async's first terminal would raise an
     ImportError (seen on CI for #8340: 'partially initialized module').
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.enums import EnumDispatchStatus
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_published_events_map,
)
from omnibase_infra.runtime.service_dispatch_result_applier import (
    build_contract_result_applier,
)
from pydantic import BaseModel

from omnimarket.models.model_delegation_run_step import ModelDelegationRunStep
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    DelegationWorkflowInput,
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

_NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
_ORCH_CONTRACT = _NODES / "node_delegation_orchestrator" / "contract.yaml"
_TENANT = "91c74442-1233-4c97-b191-911a10346fdf"
_MODEL = "model-under-test"
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
_FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"


def _contract(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), path
    return loaded


def _writer_topic() -> str:
    """The topic the run-trace WRITER consumes, read from its own contract."""
    writer = _contract(_NODES / "node_projection_run_trace" / "contract.yaml")
    topics = [
        t
        for t in writer["event_bus"]["subscribe_topics"]
        if str(t).endswith("delegation-run-step.v1")
    ]
    assert len(topics) == 1, topics
    return str(topics[0])


class _Run:
    """One gateway run driven through ``handle_async``, as the kernel calls it."""

    def __init__(self, tenant_id: str | None) -> None:
        self.handler = HandlerDelegationWorkflow()
        self.cid = uuid4()
        self.tenant_id = tenant_id

    async def step(self, payload: DelegationWorkflowInput) -> list[BaseModel]:
        output = await self.handler.handle_async(payload)
        return list(output.events)

    async def to_routing(self) -> list[BaseModel]:
        await self.step(
            ModelDelegationRequest(
                prompt="Summarise the deploy",
                task_type="summarization",
                correlation_id=self.cid,
                emitted_at=datetime.now(UTC),
                tenant_id=self.tenant_id,
            )
        )
        return await self.step(
            ModelRoutingDecision(
                correlation_id=self.cid,
                task_type="summarization",
                selected_model=_MODEL,
                selected_backend_id=uuid5(
                    NAMESPACE_DNS, f"omninode.ai/backends/{_MODEL}"
                ),
                endpoint_url="http://delegation-llm.test:8000",
                cost_tier="low",
                max_context_tokens=65536,
                max_tokens=65536,
                system_prompt="You are an assistant.",
                rationale="OMN-27474 runtime seam.",
            )
        )

    async def to_terminal(self, *, passed: bool) -> list[BaseModel]:
        await self.to_routing()
        await self.step(
            ModelInferenceResponseData(
                correlation_id=self.cid,
                content="### ANSWER\nThe deploy succeeded.",
                model_used=_MODEL,
                llm_call_id="chatcmpl-omn27474",
                latency_ms=1490,
                prompt_tokens=120,
                completion_tokens=67,
                total_tokens=187,
            )
        )
        return await self.step(
            ModelQualityGateResult(
                correlation_id=self.cid,
                passed=passed,
                quality_score=1.0 if passed else 0.1,
                failure_reasons=() if passed else ("answer too short",),
                fallback_recommended=False,
            )
        )


async def _publish(
    events: list[BaseModel], cid: UUID
) -> dict[str, list[dict[str, Any]]]:
    """Publish ``events`` through the applier the kernel builds; return payloads by topic."""
    contract = _contract(_ORCH_CONTRACT)
    topics = tuple(contract["event_bus"]["publish_topics"])
    bus = EventBusInmemory()
    await bus.start()
    seen: dict[str, list[dict[str, Any]]] = {}

    def collector(topic: str) -> Callable[[Any], Awaitable[None]]:
        async def collect(message: Any) -> None:
            envelope = ModelEventEnvelope[dict[str, Any]].model_validate_json(
                message.value
            )
            seen.setdefault(topic, []).append(envelope.payload)

        return collect

    for topic in {_writer_topic(), _COMPLETED, _FAILED}:
        await bus.subscribe(
            topic, group_id=f"omn27474-{topic}", on_message=collector(topic)
        )
    applier = build_contract_result_applier(
        event_bus=bus,
        contract_path=_ORCH_CONTRACT,
        publish_topics=topics,
        output_topic=topics[0],
        output_topic_map=load_published_events_map(
            _ORCH_CONTRACT, logging.getLogger(__name__)
        ),
        allowed_output_topics=topics,
    )
    try:
        await applier.apply(
            ModelDispatchResult(
                status=EnumDispatchStatus.SUCCESS,
                topic="onex.evt.omnibase-infra.quality-gate-result.v1",
                started_at=datetime.now(UTC),
                correlation_id=cid,
                dispatcher_id="omn27474-runtime-seam",
                output_events=events,
            )
        )
    finally:
        await bus.close()
    return seen


def _steps(seen: dict[str, list[dict[str, Any]]]) -> list[ModelDelegationRunStep]:
    return [
        ModelDelegationRunStep.model_validate(p) for p in seen.get(_writer_topic(), [])
    ]


@pytest.mark.unit
@pytest.mark.asyncio
class TestRuntimeSeamRunSteps:
    async def test_a_completed_gateway_run_publishes_its_steps_through_the_kernel_applier(
        self,
    ) -> None:
        run = _Run(_TENANT)
        seen = await _publish(await run.to_terminal(passed=True), run.cid)
        assert len(seen.get(_COMPLETED, [])) == 1, seen.keys()
        steps = _steps(seen)
        kinds = [s.step_kind.value for s in steps]
        assert kinds[0] == "request", kinds
        assert kinds[-1] == "terminal", kinds
        assert {"routing_decision", "provider_call", "quality_gate"} <= set(kinds), (
            kinds
        )
        assert [s.step_sequence for s in steps] == list(range(1, len(steps) + 1))
        assert {str(s.tenant_id) for s in steps} == {_TENANT}
        assert {s.correlation_id for s in steps} == {run.cid}

    async def test_a_failed_gateway_run_ends_its_steps_on_the_failed_terminal(
        self,
    ) -> None:
        run = _Run(_TENANT)
        seen = await _publish(await run.to_terminal(passed=False), run.cid)
        assert len(seen.get(_FAILED, [])) == 1, seen.keys()
        steps = _steps(seen)
        assert steps, seen.keys()
        assert steps[-1].step_kind.value == "terminal"
        assert steps[-1].outcome.value == "failed"
        assert {str(s.tenant_id) for s in steps} == {_TENANT}

    async def test_a_run_with_no_tenant_publishes_no_steps_but_still_its_terminal(
        self,
    ) -> None:
        run = _Run(None)
        seen = await _publish(await run.to_terminal(passed=True), run.cid)
        assert len(seen.get(_COMPLETED, [])) == 1, seen.keys()
        assert _steps(seen) == []
        # Control: the same run with a tenant does publish steps.
        control = _Run(_TENANT)
        assert _steps(
            await _publish(await control.to_terminal(passed=True), control.cid)
        )

    async def test_the_dispatcher_path_returns_no_steps_so_nothing_is_published_twice(
        self,
    ) -> None:
        run = _Run(_TENANT)
        await run.to_routing()
        await run.handler.handle(
            ModelInferenceResponseData(
                correlation_id=run.cid,
                content="### ANSWER\nThe deploy succeeded.",
                model_used=_MODEL,
                llm_call_id="chatcmpl-omn27474",
                latency_ms=1490,
                prompt_tokens=120,
                completion_tokens=67,
                total_tokens=187,
            )
        )
        events = await run.handler.handle(
            ModelQualityGateResult(
                correlation_id=run.cid,
                passed=True,
                quality_score=1.0,
                failure_reasons=(),
                fallback_recommended=False,
            )
        )
        assert not [e for e in events if isinstance(e, ModelDelegationRunStep)]
        assert [type(e).__name__ for e in events].count("ModelDelegationCompleted") == 1

    async def test_a_non_terminal_step_publishes_no_steps(self) -> None:
        run = _Run(_TENANT)
        events = await run.to_routing()
        assert events, "control: the routing step emits its next request"
        assert not [e for e in events if isinstance(e, ModelDelegationRunStep)]


@pytest.mark.unit
@pytest.mark.parametrize(
    "first",
    [
        "omnimarket.nodes.node_delegation_orchestrator.run_steps",
        "omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow",
        "omnimarket.nodes.node_delegation_orchestrator.dispatchers",
    ],
)
def test_each_module_imports_first_in_a_fresh_process(first: str) -> None:
    """R7: the runtime loads the handler without the dispatchers; no order may cycle."""
    code = (
        f"import {first}\n"
        "import omnimarket.nodes.node_delegation_orchestrator.run_steps as r\n"
        "assert callable(r.run_steps_for_terminal)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-600:]
