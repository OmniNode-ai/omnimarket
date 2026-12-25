# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC39: a cloud run's routing step names the models its route chose from.

MEASURED CAUSE (cloud dev, 2026-12-22T15:41Z). Run c9feea41-83ad-4344-8a87-fa2d247cbe0a, a
tenant-overlay (own key) run on an OpenRouter model, reached the run-trace snapshot with
five steps whose ``candidates`` were all ``[]``. Its routing decision carried the tenant key's
ordered model list (``model_candidates``, set by the overlay decision builder), but the steps of a
cloud run are built from the terminal alone (``run_steps_for_terminal`` -> ``record_bus_run``),
and the terminal does not carry that list, so ``recorder.routing`` was never given one.

These tests drive a cloud run through ``handle_async`` and the kernel's result applier, as the
runtime does, and read the routing step the run-trace writer would receive.

Failure modes, written before the change:
  C1 an own-key route with a listed model order publishes a routing step with no candidates.
  C2 the list is published out of order, or deduplicated into a different order.
  C3 a route with no list (a platform route) is given an invented candidate list.
  C4 a terminal whose workflow this process no longer holds raises instead of publishing its
     steps without candidates.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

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
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.run_steps import (
    run_steps_for_terminal,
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
# The recorded run's served model, first in its key's order, then the key's other models.
_SERVED = "example-vendor/served-model"
_KEY_ORDER = (_SERVED, "example-vendor/second-model", "example-vendor/third-model")


def _writer_topic() -> str:
    writer = yaml.safe_load(
        (_NODES / "node_projection_run_trace" / "contract.yaml").read_text("utf-8")
    )
    topics = [
        t
        for t in writer["event_bus"]["subscribe_topics"]
        if str(t).endswith("delegation-run-step.v1")
    ]
    assert len(topics) == 1, topics
    return str(topics[0])


async def _cloud_run(
    handler: HandlerDelegationWorkflow, model_candidates: tuple[str, ...]
) -> tuple[Any, list[BaseModel]]:
    """One cloud run, request to gate verdict, through ``handle_async``."""
    cid = uuid4()
    await handler.handle_async(
        ModelDelegationRequest(
            prompt="In two sentences, explain what a database index is and when it helps.",
            task_type="document",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            tenant_id=_TENANT,
        )
    )
    await handler.handle_async(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="document",
            selected_model=_SERVED,
            model_candidates=model_candidates,
            selected_backend_id=uuid5(
                NAMESPACE_DNS, "omninode.ai/backends/byok-openrouter"
            ),
            endpoint_url="https://openrouter.ai/api/v1",
            cost_tier="tenant_overlay",
            max_context_tokens=65536,
            max_tokens=4096,
            system_prompt="You are an assistant.",
            rationale="OMN-27474 cloud run candidates.",
        )
    )
    await handler.handle_async(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="A database index is a lookup structure. It helps on selective reads.",
            model_used=_SERVED,
            llm_call_id="gen-omn27474-candidates",
            latency_ms=6479,
            prompt_tokens=306,
            completion_tokens=209,
            total_tokens=515,
        )
    )
    output = await handler.handle_async(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=True,
            quality_score=1.0,
            failure_reasons=(),
            fallback_recommended=False,
        )
    )
    return cid, list(output.events)


async def _published_steps(
    events: list[BaseModel], cid: Any
) -> list[ModelDelegationRunStep]:
    """Publish through the applier the kernel builds; return the run-trace writer's input."""
    contract = yaml.safe_load(_ORCH_CONTRACT.read_text("utf-8"))
    topics = tuple(contract["event_bus"]["publish_topics"])
    bus = EventBusInmemory()
    await bus.start()
    seen: list[dict[str, Any]] = []

    async def collect(message: Any) -> None:
        seen.append(
            ModelEventEnvelope[dict[str, Any]]
            .model_validate_json(message.value)
            .payload
        )

    await bus.subscribe(
        _writer_topic(), group_id="omn27474-candidates", on_message=collect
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
                dispatcher_id="omn27474-candidates",
                output_events=events,
            )
        )
    finally:
        await bus.close()
    return [ModelDelegationRunStep.model_validate(p) for p in seen]


def _routing(steps: list[ModelDelegationRunStep]) -> ModelDelegationRunStep:
    routing = [s for s in steps if s.step_kind.value == "routing_decision"]
    assert len(routing) == 1, [s.step_kind.value for s in steps]
    return routing[0]


@pytest.mark.unit
@pytest.mark.asyncio
class TestCloudRunCandidates:
    async def test_an_own_key_route_names_its_key_models_in_order(self) -> None:
        """C1, C2."""
        cid, events = await _cloud_run(HandlerDelegationWorkflow(), _KEY_ORDER)
        routing = _routing(await _published_steps(events, cid))
        assert tuple(routing.candidates) == _KEY_ORDER
        assert routing.model_id == _SERVED

    async def test_a_route_with_no_model_list_is_given_none(self) -> None:
        """C3: no list on the decision means no candidates, never an invented one."""
        cid, events = await _cloud_run(HandlerDelegationWorkflow(), ())
        routing = _routing(await _published_steps(events, cid))
        assert tuple(routing.candidates) == ()
        assert routing.model_id == _SERVED, (
            "control: the routing step itself is published"
        )

    async def test_a_terminal_without_its_workflow_still_publishes_steps(self) -> None:
        """C4: a process that holds no workflow for the run publishes its steps, no candidates.

        The workflow store is shared by every handler in a process, so the case is a
        correlation the store never held (a terminal replayed into a fresh process).
        """
        handler = HandlerDelegationWorkflow()
        _cid, events = await _cloud_run(handler, _KEY_ORDER)
        unheld = uuid4()
        assert handler.recorded_route_candidates(unheld) == ()
        steps = run_steps_for_terminal(
            events, handler=handler, correlation_id=unheld, tenant_id=_TENANT
        )
        routing = _routing(steps)
        assert tuple(routing.candidates) == ()
        assert steps[-1].step_kind.value == "terminal"
