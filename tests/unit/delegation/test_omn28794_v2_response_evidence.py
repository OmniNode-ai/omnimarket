# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28794: a routed terminal retains only its answer's contract evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    ModelDelegationContractEvidence,
    ModelDelegationRawResponse,
    ModelDelegationRequest,
    ModelInferenceResponseData,
)
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as workflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_terminal_v2 import (
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
    ModelDelegationTerminalFailedUnroutedV2,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]


@pytest.fixture
def run() -> tuple[workflow.HandlerDelegationWorkflow, UUID]:
    handler = workflow.HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            correlation_id=cid,
            task_type="test",
            prompt="Write unit tests.",
            emitted_at=datetime.now(UTC),
            tenant_id="test-tenant",
        )
    )
    return handler, cid


def _answer(
    handler: workflow.HandlerDelegationWorkflow,
    cid: UUID,
    name: str,
    *,
    passed: bool,
    unmarked: bool = False,
    with_evidence: bool = True,
) -> tuple[list[BaseModel], ModelDelegationContractEvidence | None]:
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="test",
            selected_model="requested-model",
            selected_backend_id=uuid4(),
            selected_backend_ref=name,
            endpoint_url="https://provider.invalid/v1/chat/completions",
            cost_tier="low",
            tier_name="free_local",
            max_context_tokens=65536,
            max_tokens=4096,
            system_prompt="Write tests.",
            rationale="Synthetic retry.",
        )
    )
    state = handler.workflows[cid]
    contract = state.effective_deliverable_contract
    assert contract is not None
    assert contract.render_start_marker
    assert state.response_contract_sha256
    assert state.current_inference_attempt_id is not None
    text = f"def test_{name}():\n    assert True"
    raw = (
        "I have no deliverable."
        if unmarked
        else f"{contract.render_start_marker}\n{text}"
    )
    origin: dict[str, str] = {}
    if "provider_response_id" in ModelDelegationRawResponse.model_fields:
        origin = {
            "provider_response_id": f"id-{name}",
            "provider_reported_model": f"proxy-{name}",
        }
    evidence = (
        ModelDelegationContractEvidence(
            conveyed=True,
            validated=False,
            output_shape=contract.output_shape,
            contract_sha256=state.response_contract_sha256,
            channel="messages[0].content",
            raw_response=ModelDelegationRawResponse.model_validate(
                {
                    **ModelDelegationRawResponse.from_provider_content(
                        raw, source_field="choices[0].message.content"
                    ).model_dump(),
                    **origin,
                }
            ),
        )
        if with_evidence
        else None
    )
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            inference_attempt_id=state.current_inference_attempt_id,
            content=raw,
            model_used=f"proxy-{name}",
            llm_call_id=f"id-{name}",
            latency_ms=10,
            prompt_tokens=5,
            completion_tokens=3,
            total_tokens=8,
            response_contract_evidence=evidence,
        )
    )
    assert state.inference_content == ("" if unmarked else text)
    events = handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=passed,
            quality_score=0.95 if passed else 0.10,
            failure_reasons=() if passed else ("assertions_missing",),
            fallback_recommended=False,
        ),
        max_escalation_attempts=0,
    )
    if evidence is not None:
        evidence = evidence.model_copy(update={"validated": passed})
    return events, evidence


@pytest.fixture
def retry(
    run: tuple[workflow.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[workflow.HandlerDelegationWorkflow, UUID]:
    monkeypatch.setattr(workflow, "is_free_tier", lambda _: True)
    monkeypatch.setattr(workflow, "tier_max_retries", lambda _: 1)
    _answer(*run, "first", passed=False)
    return run


@pytest.mark.parametrize("passed", [True, False])
@pytest.mark.parametrize("with_evidence", [True, False])
def test_routed_terminal_carries_only_final_evidence(
    retry: tuple[workflow.HandlerDelegationWorkflow, UUID],
    passed: bool,
    with_evidence: bool,
) -> None:
    events, evidence = _answer(
        *retry, "last", passed=passed, with_evidence=with_evidence
    )
    cls = (
        ModelDelegationTerminalCompletedV2
        if passed
        else ModelDelegationTerminalFailedRoutedV2
    )
    v1 = ModelDelegationCompleted if passed else ModelDelegationFailed
    (terminal,) = [event for event in events if isinstance(event, cls)]
    (legacy,) = [event for event in events if isinstance(event, v1)]
    assert len(terminal.escalation_history) == 2
    assert "test_last" in terminal.content
    assert legacy.response_contract_evidence == evidence
    restored = cls.model_validate_json(terminal.model_dump_json())
    if "response_contract_evidence" in cls.model_fields and evidence is not None:
        assert getattr(restored, "response_contract_evidence", None) == evidence
    else:
        assert "response_contract_evidence" not in restored.model_dump()


def test_retained_draft_never_inherits_evidence_from_the_rejected_retry(
    retry: tuple[workflow.HandlerDelegationWorkflow, UUID],
) -> None:
    events, evidence = _answer(*retry, "last", passed=False, unmarked=True)
    assert evidence is not None
    for cls in (ModelDelegationFailed, ModelDelegationTerminalFailedRoutedV2):
        (terminal,) = [event for event in events if isinstance(event, cls)]
        assert "test_first" in terminal.content
        assert terminal.escalation_history[0]["supplied_response"] is True
        assert "response_contract_evidence" not in terminal.model_dump()


def test_empty_extraction_without_a_retained_draft_still_reports_the_failed_answer(
    run: tuple[workflow.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workflow, "tier_max_retries", lambda _: 0)
    events, evidence = _answer(*run, "only", passed=False, unmarked=True)
    assert evidence is not None
    for cls in (ModelDelegationFailed, ModelDelegationTerminalFailedRoutedV2):
        (terminal,) = [event for event in events if isinstance(event, cls)]
        assert terminal.content == ""
        if "response_contract_evidence" in cls.model_fields:
            assert getattr(terminal, "response_contract_evidence", None) == evidence


def test_unrouted_failure_has_no_contract_evidence(
    run: tuple[workflow.HandlerDelegationWorkflow, UUID],
) -> None:
    handler, cid = run
    events = handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=cid,
            origin_topic=TOPIC_ID_ROUTING_REQUEST,
            failure_class="ProtocolConfigurationError",
            failure_code="ONEX_CORE_041_INVALID_CONFIGURATION",
            failure_reason="No routing decision",
            retryable=False,
        )
    )
    (terminal,) = [
        event
        for event in events
        if isinstance(event, ModelDelegationTerminalFailedUnroutedV2)
    ]
    assert "response_contract_evidence" not in terminal.model_dump()
