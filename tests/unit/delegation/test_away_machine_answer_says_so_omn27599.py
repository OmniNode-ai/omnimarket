# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tenant machine that has gone away is named on the answer that replaces it."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

import omnimarket
from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.contract_topics import contract_topic
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_receipt_render import (
    render_workflow_receipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_store import (
    ModelWorkflowRow,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import TENANT_OVERLAY_TABLE
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import Bus, plugin_config
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]
PROVIDER_MODEL = "provider-model-a"
OWN_MODEL = "tenant-own-model"
MACHINE = "edge-1"
COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
REQUEST = "onex.cmd.omnibase-infra.delegation-request.v1"
CONTRACT = (
    Path(omnimarket.__file__).parent
    / "nodes"
    / "node_delegation_routing_reducer"
    / "contract.yaml"
)
GOOD = (
    "### ANSWER\nAccording to Section 2 of the runtime design, validation belongs at "
    "the ingress boundary before dispatch. As shown in (Gray, 2026) and the references "
    "in [3], early validation lowers the risk of malformed payloads entering the bus, "
    "because rejected requests never reach the handlers; therefore the evidence favors "
    "front-loading the check."
)


@pytest.fixture(autouse=True)
def _tenant_overlays(monkeypatch: pytest.MonkeyPatch) -> None:
    db = InmemoryDatabaseAdapter()
    for tenant_id in (T1, T2):
        db.upsert(
            TENANT_OVERLAY_TABLE,
            "tenant_id,task_type",
            {
                "tenant_id": tenant_id,
                "task_type": "research",
                "backend_id": "tenant-provider",
                "provider": "fixture-provider",
                "endpoint_url": "https://provider.test/v1/chat/completions",
                "model_name": PROVIDER_MODEL,
                "secret_ref": "tenant-key-ref",
                "timeout_ms": 30000,
                "max_tokens": 4096,
            },
        )
    monkeypatch.setattr(routing_intent_decider, "resolve_tenant_overlay_db", lambda: db)


async def _decision_payload(
    bus: Bus, tenant_id: str, correlation_id: Any = None
) -> dict[str, Any]:
    correlation_id = correlation_id or uuid4()
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    decision: asyncio.Future[object] = asyncio.get_running_loop().create_future()

    async def collect(message: ModelEventMessage) -> None:
        envelope = ModelEventEnvelope[object].model_validate_json(message.value)
        if envelope.correlation_id == correlation_id and not decision.done():
            decision.set_result(envelope.payload)

    await bus.event_bus.subscribe(
        contract_topic(CONTRACT, "publish_topics", "routing-decision.v1"),
        group_id=str(correlation_id),
        on_message=collect,
    )
    manifest = discover_contracts_from_paths([CONTRACT])
    assert not manifest.errors
    engine = MessageDispatchEngine()
    await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus.event_bus,
        container=container,
        environment="local",
    )
    engine.freeze()
    request = ModelEventEnvelope[object](
        payload={
            "intent": "routing_reducer",
            "payload": {
                "prompt": "Name the capital of France.",
                "task_type": "research",
                "correlation_id": str(correlation_id),
                "max_tokens": 32,
                "emitted_at": datetime.now(UTC).isoformat(),
                "tenant_id": tenant_id,
            },
            "excluded_backend_refs": [],
        },
        correlation_id=correlation_id,
        event_type="omnibase-infra.delegation-routing-request",
    )
    await bus.event_bus.publish(
        TOPIC_ID_ROUTING_REQUEST, None, request.model_dump_json().encode(), None
    )
    payload = await asyncio.wait_for(decision, timeout=30)
    assert isinstance(payload, dict)
    return payload


async def _away_bus() -> Bus:
    bus = await Bus().start()
    await bus.session(T1, MACHINE, served_models=(OWN_MODEL,))
    await bus.session(T1, MACHINE, "TERMINATED", served_models=(OWN_MODEL,))
    return bus


async def test_away_machine_answer_says_so_ended_machine_is_named_on_decision() -> None:
    payload = await _decision_payload(await _away_bus(), T1)
    assert payload["selected_model"] == PROVIDER_MODEL
    assert "Own machine away:" in payload["rationale"]
    assert repr(MACHINE) in payload["rationale"]


async def test_away_machine_answer_says_so_no_machine_carries_no_away_machine() -> None:
    payload = await _decision_payload(await Bus().start(), T1)
    assert "Own machine away:" not in payload["rationale"]


async def test_away_machine_answer_says_so_attached_machine_carries_no_away_machine() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, MACHINE, served_models=(OWN_MODEL,))
    payload = await _decision_payload(bus, T1)
    assert "Own machine away:" not in payload["rationale"]


async def test_away_machine_answer_says_so_other_tenant_carries_no_away_machine() -> (
    None
):
    payload = await _decision_payload(await _away_bus(), T2)
    assert "Own machine away:" not in payload["rationale"]


async def _receipt(terminal: dict[str, Any], topic: str = COMPLETED) -> Any:
    row = FakeRow(UUID(T1), UUID(terminal["correlation_id"]))
    await HandlerGatewayWorkflowTerminal(
        FakeTerminalStore([row]), FakeDeadLetter()
    ).handle(ModelDelegationTerminalEnvelope(topic=topic, payload=terminal))
    c = row.columns
    now = datetime.now(UTC)
    return render_workflow_receipt(
        ModelWorkflowRow(
            workflow_id=row.workflow_id,
            tenant_id=row.tenant_id,
            workflow_type="delegate-skill",
            status=row.status,
            envelope_id=uuid4(),
            correlation_id=row.correlation_id,
            command_topic=REQUEST,
            submitted_at=now,
            updated_at=now,
            terminal_model_used=c.get("model_used"),
            terminal_total_tokens=c.get("total_tokens"),
            terminal_prompt_tokens=c.get("prompt_tokens"),
            terminal_completion_tokens=c.get("completion_tokens"),
            terminal_latency_ms=c.get("latency_ms"),
            terminal_route=c.get("route"),
            terminal_provider=c.get("provider"),
            terminal_credential_source=c.get("credential_source"),
            result_content=c.get("content"),
            terminal_failure_reason=c.get("failure_reason"),
            terminal_rule_evaluations=c.get("rule_evaluations"),
        ),
        "test-runner",
    )


async def _run_chain(bus: Bus, tenant_id: str) -> tuple[dict[str, Any], Any]:
    from omnibase_core.models.delegation.wire import ModelInferenceResponseData

    from omnimarket.models.delegation.wire.model_routing_decision import (
        ModelRoutingDecision,
    )

    correlation_id = uuid4()
    payload = await _decision_payload(bus, tenant_id, correlation_id)
    request = ModelDelegationRequest(
        prompt="Name the capital of France.",
        task_type="research",
        correlation_id=correlation_id,
        max_tokens=4096,
        emitted_at=datetime.now(UTC),
        tenant_id=tenant_id,
    )
    workflow = HandlerDelegationWorkflow(workflows={})
    workflow.handle_delegation_request(request)
    intent = workflow.handle_routing_decision(
        ModelRoutingDecision.model_validate(payload)
    )[0]
    response = ModelInferenceResponseData(
        correlation_id=intent.correlation_id,
        content=GOOD,
        model_used=intent.model,
        llm_call_id="chatcmpl-test",
        latency_ms=1,
        prompt_tokens=100,
        completion_tokens=200,
        total_tokens=300,
    )
    gate_result = HandlerQualityGateIntent().handle(
        workflow.handle_inference_response(response)[0]
    )
    assert gate_result.passed is True
    events = workflow.handle_gate_result(gate_result)
    assert events
    [completed] = [e for e in events if type(e).__name__ == "ModelDelegationCompleted"]
    terminal = completed.model_dump(mode="json")
    return terminal, await _receipt(terminal)


async def test_away_machine_answer_says_so_passing_answer_names_away_machine() -> None:
    terminal, receipt = await _run_chain(await _away_bus(), T1)
    evaluations = [
        e for e in terminal["rule_evaluations"] if e.get("rule") == "own_machine_away"
    ]
    assert len(evaluations) == 1
    assert evaluations[0]["enforcement"] == "scored"
    assert evaluations[0]["passed"] is False
    assert MACHINE in evaluations[0]["detail"]
    assert "away" in evaluations[0]["detail"]
    assert receipt.own_machine_away == evaluations[0]["detail"]


async def test_away_machine_answer_says_so_no_away_machine_no_rule_evaluation() -> None:
    terminal, receipt = await _run_chain(await Bus().start(), T1)
    assert not [
        e
        for e in terminal.get("rule_evaluations", [])
        if e.get("rule") == "own_machine_away"
    ]
    assert "own_machine_away" not in receipt.model_dump(mode="json")


async def test_away_machine_answer_says_so_when_the_other_model_fails_too() -> None:
    """The task failed, and the person still reads that their own computer was away."""
    from omnibase_core.models.delegation.wire import ModelInferenceResponseData

    from omnimarket.models.delegation.wire.model_routing_decision import (
        ModelRoutingDecision,
    )

    correlation_id = uuid4()
    payload = await _decision_payload(await _away_bus(), T1, correlation_id)
    workflow = HandlerDelegationWorkflow(workflows={})
    workflow.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Name the capital of France.",
            task_type="research",
            correlation_id=correlation_id,
            max_tokens=4096,
            emitted_at=datetime.now(UTC),
            tenant_id=T1,
        )
    )
    intent = workflow.handle_routing_decision(
        ModelRoutingDecision.model_validate(payload)
    )[0]
    events = workflow.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=intent.correlation_id,
            content="",
            model_used=intent.model,
            llm_call_id="chatcmpl-test",
            latency_ms=1,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            error_message="the provider refused the request (401)",
        )
    )
    failed = [e for e in events if type(e).__name__ == "ModelDelegationFailed"]
    assert len(failed) == 1, [type(e).__name__ for e in events]
    receipt = await _receipt(failed[0].model_dump(mode="json"), FAILED)
    assert receipt.status == "failed"
    # A failed task carries it in its reason, behind the cause; an onex shows a sentence of it.
    cause, _, away = str(receipt.terminal_failure_reason).partition("Own machine away:")
    assert "401" in cause or "refused" in cause, cause
    assert MACHINE in away
