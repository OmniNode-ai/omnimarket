# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Tests for the delegation orchestrator FSM handler.

Covers:
- Happy path: request -> route -> infer -> gate pass -> completed
- Gate fail: request -> route -> infer -> gate fail -> failed event
- Duplicate event: same correlation_id twice -> idempotent
- Out-of-order: gate result before inference -> held (no processing)
- Invalid state transitions

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    EnumDelegationTerminalFailureCause,
)

from omnimarket.config.settings import Settings
from omnimarket.models.delegation.llm_cost_routing.model_llm_delegation_escalation_triggered_event import (
    ModelLlmDelegationEscalationTriggeredEvent,
)
from omnimarket.models.model_usage_call_event import ModelUsageCallEvent
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import (
    EnumDelegationState,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_compliance_loop import (
    HandlerComplianceLoop,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    DelegationWorkflowState,
    HandlerDelegationWorkflow,
    InvalidStateTransitionError,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationFailed,
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_max_escalations,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = pytest.mark.usefixtures("stub_provider_quota_reader")

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_request(
    correlation_id: UUID | None = None,
    task_type: str = "test",
    prompt: str = "Write unit tests for verify_registration.py",
) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt=prompt,
        task_type=task_type,  # type: ignore[arg-type]
        correlation_id=correlation_id or uuid4(),
        emitted_at=datetime.now(UTC),
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("request_tenant", "lane_tenant", "expected"),
    [
        (None, "dev-tenant", "dev-tenant"),
        ("request-tenant", "dev-tenant", "request-tenant"),
        (None, "", None),
        ("", "dev-tenant", "dev-tenant"),
    ],
)
def test_routing_intent_carries_the_pinned_tenant(
    monkeypatch: pytest.MonkeyPatch,
    request_tenant: str | None,
    lane_tenant: str,
    expected: str | None,
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow.get_settings",
        lambda: Settings(onex_tenant_id=lane_tenant),
    )
    request = _make_request().model_copy(update={"tenant_id": request_tenant})
    handler = HandlerDelegationWorkflow(workflows={})
    intent = handler.handle_delegation_request(request)[0]
    assert intent.payload.tenant_id == expected
    assert request.tenant_id == request_tenant
    assert handler._workflows[request.correlation_id].request is request
    if request_tenant or not lane_tenant:
        assert intent.payload is request
    replay = handler.handle_delegation_request(request)[0]
    assert replay.payload.tenant_id == expected


def _make_routing_decision(
    correlation_id: UUID,
    task_type: str = "test",
    api_key_ref: str | None = None,
    max_tokens: int = 65536,
) -> ModelRoutingDecision:
    from uuid import NAMESPACE_DNS, uuid5

    return ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type=task_type,
        selected_model="qwen3-coder-30b",
        selected_backend_id=uuid5(
            NAMESPACE_DNS, "omninode.ai/backends/qwen3-coder-30b"
        ),
        endpoint_url="http://192.168.86.201:8000",  # onex-allow-internal-ip OMN-10865 reason="delegation test fixture for local AIPC LLM endpoint"
        api_key_ref=api_key_ref,
        cost_tier="low",
        max_context_tokens=65536,
        # OMN-13345: contract-declared per-backend output ceiling carried onto
        # the decision; the orchestrator must post THIS on the wire, not the
        # request's 8192 default.
        max_tokens=max_tokens,
        system_prompt="You are a test generation assistant.",
        rationale="Task 'test' routed to qwen3-coder-30b.",
    )


def _make_inference_response(
    correlation_id: UUID,
    content: str = "def test_foo():\n    pass",
    model_used: str = "qwen3-coder-30b",
    latency_ms: int = 0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    llm_call_id: str = "",
) -> ModelInferenceResponseData:
    if content and not content.startswith("### ANSWER"):
        content = f"### ANSWER\n{content}"
    return ModelInferenceResponseData(
        correlation_id=correlation_id,
        content=content,
        model_used=model_used,
        llm_call_id=llm_call_id,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def _make_gate_result(
    correlation_id: UUID,
    passed: bool = True,
    quality_score: float = 0.9,
    failure_reasons: tuple[str, ...] = (),
    fallback_recommended: bool = False,
) -> ModelQualityGateResult:
    return ModelQualityGateResult(
        correlation_id=correlation_id,
        passed=passed,
        quality_score=quality_score,
        failure_reasons=failure_reasons,
        fallback_recommended=fallback_recommended,
    )


# ---------------------------------------------------------------------------
# Tests: Contract backend max_tokens threading (OMN-13345)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestContractBackendMaxTokens:
    """Regression: the orchestrator posts the contract-declared per-backend
    output ceiling carried on the routing decision, NOT the delegation request's
    max_tokens (hard-capped at the 8192 ``DELEGATION_MAX_TOKENS_HARD_LIMIT``
    default).

    Same defect class as OMN-13342/#1282 (generation path): without this the
    request value truncates cloud GLM (finish_reason=length) and the quality
    gate scores low on every escalated cloud up-tier. This is the bus-native
    delegation-request command path the live prober exercised, plus the
    escalation re-dispatch to the next tier.
    """

    def test_initial_routing_decision_posts_backend_ceiling_not_request_default(
        self,
    ) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)
        # The live bus request carries a small default ceiling that previously
        # was posted verbatim (truncating cloud GLM). It is well below the
        # contract backend ceiling of 65536.
        assert request.max_tokens < 65536
        handler.handle_delegation_request(request)

        # Production cloud-glm declares max_tokens: 65536 in bifrost_delegation.yaml.
        decision = _make_routing_decision(cid, max_tokens=65536)
        intents = handler.handle_routing_decision(decision)

        assert len(intents) == 1
        intent = intents[0]
        assert isinstance(intent, ModelInferenceIntent)
        # The wire ceiling MUST be the contract backend value, not the 8192
        # request default that previously truncated cloud GLM.
        assert intent.max_tokens == 65536
        assert intent.max_tokens != request.max_tokens

    def test_initial_routing_decision_threads_explicit_non_default_ceiling(
        self,
    ) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        handler.handle_delegation_request(_make_request(correlation_id=cid))

        # An explicit non-default, non-production ceiling proves the value is
        # threaded from the decision rather than hardcoded.
        decision = _make_routing_decision(cid, max_tokens=12345)
        intents = handler.handle_routing_decision(decision)

        assert len(intents) == 1
        assert isinstance(intents[0], ModelInferenceIntent)
        assert intents[0].max_tokens == 12345

    def test_escalation_re_dispatch_posts_next_tier_backend_ceiling(self) -> None:
        """Escalation re-entry (ESCALATING -> ROUTED with a fresh decision) must
        post the NEW tier's contract ceiling — the exact path the live prober
        re-dispatched through the routing reducer."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)
        handler.handle_delegation_request(request)

        # Tier 1 routes with a small ceiling.
        first = _make_routing_decision(cid, max_tokens=8192)
        first_intents = handler.handle_routing_decision(first)
        assert isinstance(first_intents[0], ModelInferenceIntent)
        assert first_intents[0].max_tokens == 8192

        # Drive into the documented escalation re-entry condition: state ROUTED
        # with routing_decision cleared and the in-flight intent reset, so the
        # next routing decision is processed as the up-tier re-dispatch.
        workflow = handler.workflows[cid]
        workflow.state = EnumDelegationState.ROUTED
        workflow.routing_decision = None
        workflow.inference_intent_in_flight = False

        # The escalated tier (e.g. cloud-glm) carries the larger 65536 ceiling.
        second = _make_routing_decision(cid, max_tokens=65536)
        second_intents = handler.handle_routing_decision(second)

        assert len(second_intents) == 1
        assert isinstance(second_intents[0], ModelInferenceIntent)
        # The re-dispatch posts the escalated backend's contract ceiling, not the
        # request default and not the prior tier's smaller value.
        assert second_intents[0].max_tokens == 65536
        assert second_intents[0].max_tokens != request.max_tokens


@pytest.mark.unit
class TestRequestMaxTokensReachesProvider:
    """The request's own output limit, below the backend ceiling, is what the
    inference intent posts; a limit above the ceiling is bounded by it."""

    def _intent_max_tokens(
        self, request_max_tokens: int | None, backend_ceiling: int
    ) -> int:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)
        if request_max_tokens is not None:
            request = request.model_copy(update={"max_tokens": request_max_tokens})
        handler.handle_delegation_request(request)
        intents = handler.handle_routing_decision(
            _make_routing_decision(cid, max_tokens=backend_ceiling)
        )
        assert isinstance(intents[0], ModelInferenceIntent)
        return intents[0].max_tokens

    def test_small_request_limit_reaches_the_provider_call(self) -> None:
        assert self._intent_max_tokens(3, 65536) == 3

    def test_request_limit_is_bounded_by_the_backend_ceiling(self) -> None:
        assert self._intent_max_tokens(4096, 1024) == 1024

    def test_generous_request_limit_posts_the_backend_ceiling(self) -> None:
        assert self._intent_max_tokens(None, 65536) == 65536

    def test_escalation_re_dispatch_keeps_the_request_limit(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid).model_copy(update={"max_tokens": 3})
        handler.handle_delegation_request(request)
        handler.handle_routing_decision(_make_routing_decision(cid, max_tokens=8192))
        workflow = handler.workflows[cid]
        workflow.state = EnumDelegationState.ROUTED
        workflow.routing_decision = None
        workflow.inference_intent_in_flight = False
        second = handler.handle_routing_decision(
            _make_routing_decision(cid, max_tokens=65536)
        )
        assert isinstance(second[0], ModelInferenceIntent)
        assert second[0].max_tokens == 3


# OMN-16891: the ceiling tier slot is named ``claude`` as a stable identifier,
# not a provider claim (see routing_tiers.yaml).
_CEILING_TIER_NAME = "claude"


def _task_class_tier_order(task_type: str) -> tuple[str, ...]:
    """Read a task class's declared, closed escalation ladder from contract.

    Fixtures that restate the ladder as a literal go stale silently the moment
    a rung is added; reading it keeps the test honest about what it exercises.
    """
    import yaml as _yaml

    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "omnimarket"
        / "configs"
        / "task_class_contracts.v1.yaml"
    )
    contract = _yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    entry = contract["task_classes"][task_type]
    return tuple((entry.get("escalation_policy") or {}).get("tier_order") or ())


# ---------------------------------------------------------------------------
# Tests: Happy Path
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_canonical_handle_routes_supported_payloads() -> None:
    assert inspect.iscoroutinefunction(HandlerDelegationWorkflow.handle)
    assert inspect.iscoroutinefunction(HandlerComplianceLoop.handle)

    handler = HandlerDelegationWorkflow()
    request = _make_request(correlation_id=uuid4())

    output_events = asyncio.run(handler.handle(request))

    assert len(output_events) == 1
    assert isinstance(output_events[0], ModelRoutingIntent)
    with pytest.raises(ValueError, match="Unsupported delegation workflow payload"):
        asyncio.run(handler.handle(object()))
    assert asyncio.run(HandlerComplianceLoop().handle(object())) is None


@pytest.mark.unit
class TestHappyPath:
    """Test the full happy path: request -> route -> infer -> gate pass -> completed."""

    def test_full_delegation_flow_produces_completed_event(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)

        # Step 1: Handle request -> emits routing intent
        intents = handler.handle_delegation_request(request)
        assert len(intents) == 1
        assert isinstance(intents[0], ModelRoutingIntent)
        assert intents[0].intent == "routing_reducer"
        assert handler.workflows[cid].state == EnumDelegationState.RECEIVED

        # Step 2: Handle routing decision -> emits inference intent
        decision = _make_routing_decision(cid)
        intents = handler.handle_routing_decision(decision)
        assert len(intents) == 1
        assert isinstance(intents[0], ModelInferenceIntent)
        assert intents[0].intent == "llm_inference"
        assert handler.workflows[cid].state == EnumDelegationState.ROUTED

    def test_routing_decision_passes_api_key_ref_not_secret_value(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)
        handler.handle_delegation_request(request)

        intents = handler.handle_routing_decision(
            _make_routing_decision(cid, api_key_ref="GEMINI_API_KEY")
        )

        assert len(intents) == 1
        assert isinstance(intents[0], ModelInferenceIntent)
        assert intents[0].api_key_ref == "GEMINI_API_KEY"
        assert not hasattr(intents[0], "api_key")

        # Step 3: Handle inference response -> emits quality gate intent
        response = _make_inference_response(
            correlation_id=cid,
            content="### ANSWER\ndef test_verify_registration():\n    assert True",
            model_used="qwen3-coder-30b",
            latency_ms=1200,
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            llm_call_id="chatcmpl-abc123",
        )
        intents = handler.handle_inference_response(response)
        assert len(intents) == 1
        assert isinstance(intents[0], ModelQualityGateIntent)
        assert intents[0].intent == "quality_gate"
        assert handler.workflows[cid].state == EnumDelegationState.INFERENCE_COMPLETED

        # Step 4: Handle gate result (pass) -> emits the single canonical
        # terminal only. OMN-13629: the legacy compat task-delegated.v1 twin is
        # no longer emitted. OMN-15051: the secondary baseline-intent command
        # (dead-end publish, zero Kafka consumers) was removed too, so the
        # completed path is 1 event, not 2.
        gate = _make_gate_result(cid, passed=True, quality_score=0.9)
        intents = handler.handle_gate_result(gate)
        # OMN-27474 r6 G5: a run's usage calls ride beside its terminal, on their own topic.
        intents = [e for e in intents if not isinstance(e, ModelUsageCallEvent)]
        assert len(intents) == 1
        assert isinstance(intents[0], ModelDelegationCompleted)
        assert handler.workflows[cid].state == EnumDelegationState.COMPLETED

        result: ModelDelegationResult = intents[0]
        assert result.correlation_id == cid
        assert result.quality_passed is True
        assert result.quality_score == pytest.approx(0.9)
        assert result.model_used == "qwen3-coder-30b"
        assert result.task_type == "test"
        assert result.fallback_to_claude is False
        assert result.failure_reason == ""
        assert result.prompt_tokens == 100
        assert result.completion_tokens == 50
        assert result.total_tokens == 150
        # final_attempt_cost/cumulative_attempt_cost on the canonical terminal
        # carry the same measured candidate cost the removed baseline intent's
        # candidate_cost_usd used to carry (OMN-15051).
        assert result.final_attempt_cost == pytest.approx(0.0)
        assert result.cumulative_attempt_cost == pytest.approx(0.0)

        # OMN-13629: NO compat ModelTaskDelegatedEvent is emitted.
        from omnimarket.nodes.node_delegation_orchestrator.models.model_task_delegated_event import (
            ModelTaskDelegatedEvent,
        )

        assert not any(isinstance(e, ModelTaskDelegatedEvent) for e in intents)

    def test_completed_result_has_positive_latency(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)

        handler.handle_delegation_request(request)
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(_make_inference_response(correlation_id=cid))
        intents = handler.handle_gate_result(_make_gate_result(cid, passed=True))

        assert isinstance(intents[0], ModelDelegationCompleted)
        result: ModelDelegationResult = intents[0]
        assert result.latency_ms >= 0


# ---------------------------------------------------------------------------
# Tests: Gate Failure
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGateFailure:
    """Test gate fail: request -> route -> infer -> gate fail -> failed event."""

    def test_gate_fail_produces_failed_event(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(
            _make_inference_response(
                correlation_id=cid,
                content="I'm sorry, I cannot help with that.",
            )
        )

        gate = _make_gate_result(
            cid,
            passed=False,
            quality_score=0.2,
            failure_reasons=("REFUSAL: detected refusal phrases: i'm sorry",),
            fallback_recommended=True,
        )
        intents = handler.handle_gate_result(gate)

        # OMN-13629: single canonical delegation-failed terminal (no baseline on
        # failure, no compat twin).
        assert len(intents) == 1
        assert isinstance(intents[0], ModelDelegationFailed)
        assert handler.workflows[cid].state == EnumDelegationState.FAILED

        result: ModelDelegationResult = intents[0]
        assert result.quality_passed is False
        assert result.fallback_to_claude is True
        assert "REFUSAL" in result.failure_reason

        # OMN-13629: NO compat ModelTaskDelegatedEvent is emitted on failure.
        from omnimarket.nodes.node_delegation_orchestrator.models.model_task_delegated_event import (
            ModelTaskDelegatedEvent,
        )

        assert not any(isinstance(e, ModelTaskDelegatedEvent) for e in intents)

    def test_gate_fail_without_fallback(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(
            _make_inference_response(
                correlation_id=cid,
                content="some short content",
            )
        )

        gate = _make_gate_result(
            cid,
            passed=False,
            quality_score=0.5,
            failure_reasons=("TASK_MISMATCH: missing markers",),
            fallback_recommended=False,
        )
        intents = handler.handle_gate_result(gate)

        assert isinstance(intents[0], ModelDelegationFailed)
        result: ModelDelegationResult = intents[0]
        assert result.fallback_to_claude is True
        assert result.quality_passed is False
        # OMN-21077: a code-class refusal names the failed criterion, not its score.
        assert result.failure_reason.startswith("acceptance_criteria_failed:")
        assert "TASK_MISMATCH: missing markers" in result.failure_reason
        assert "acceptance=executed_tests" in result.failure_reason


# ---------------------------------------------------------------------------
# Tests: Idempotency / Duplicate Events
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestIdempotency:
    """Test duplicate event handling: same correlation_id twice -> no double processing."""

    def test_pending_duplicate_request_replays_routing_once(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)

        intents1 = handler.handle_delegation_request(request)
        assert len(intents1) == 1

        intents2 = handler.handle_delegation_request(request)
        assert len(intents2) == 1

        intents3 = handler.handle_delegation_request(request)
        assert len(intents3) == 0

    def test_duplicate_request_after_routing_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        request = _make_request(correlation_id=cid)

        handler.handle_delegation_request(request)
        handler.handle_routing_decision(_make_routing_decision(cid))

        intents = handler.handle_delegation_request(request)
        assert len(intents) == 0

    def test_duplicate_routing_decision_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        decision = _make_routing_decision(cid)

        intents1 = handler.handle_routing_decision(decision)
        assert len(intents1) == 1

        intents2 = handler.handle_routing_decision(decision)
        assert len(intents2) == 0

    def test_duplicate_inference_response_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))

        intents1 = handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="test content")
        )
        assert len(intents1) == 1

        intents2 = handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="test content again")
        )
        assert len(intents2) == 0

    def test_request_after_completion_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(
            _make_inference_response(
                correlation_id=cid, content="def test_x():\n    pass"
            )
        )
        handler.handle_gate_result(_make_gate_result(cid, passed=True))

        assert handler.workflows[cid].state == EnumDelegationState.COMPLETED
        intents = handler.handle_delegation_request(_make_request(correlation_id=cid))
        assert len(intents) == 0


# ---------------------------------------------------------------------------
# Tests: Out-of-Order Events
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestOutOfOrder:
    """Test out-of-order events: events for wrong state are held/ignored."""

    def test_gate_result_before_inference_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))

        # Gate result arrives before inference (out of order)
        gate = _make_gate_result(cid, passed=True)
        intents = handler.handle_gate_result(gate)
        assert len(intents) == 0
        assert handler.workflows[cid].state == EnumDelegationState.ROUTED

    def test_inference_before_routing_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))

        # Inference arrives before routing decision
        intents = handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="content")
        )
        assert len(intents) == 0
        assert handler.workflows[cid].state == EnumDelegationState.RECEIVED

    def test_routing_for_unknown_correlation_id_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        decision = _make_routing_decision(uuid4())

        intents = handler.handle_routing_decision(decision)
        assert len(intents) == 0

    def test_gate_for_unknown_correlation_id_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        gate = _make_gate_result(uuid4(), passed=True)

        intents = handler.handle_gate_result(gate)
        assert len(intents) == 0

    def test_inference_for_unknown_correlation_id_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()

        intents = handler.handle_inference_response(
            _make_inference_response(correlation_id=uuid4(), content="content")
        )
        assert len(intents) == 0


# ---------------------------------------------------------------------------
# Tests: FSM State Transitions
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestFSMTransitions:
    """Test FSM state transition enforcement."""

    def test_valid_transition_received_to_routed(self) -> None:
        handler = HandlerDelegationWorkflow()
        workflow = DelegationWorkflowState(correlation_id=uuid4())
        handler._advance(workflow, EnumDelegationState.ROUTED)
        assert workflow.state == EnumDelegationState.ROUTED

    def test_invalid_transition_received_to_completed(self) -> None:
        handler = HandlerDelegationWorkflow()
        workflow = DelegationWorkflowState(correlation_id=uuid4())
        with pytest.raises(
            InvalidStateTransitionError, match="Invalid state transition"
        ):
            handler._advance(workflow, EnumDelegationState.COMPLETED)

    def test_terminal_state_cannot_transition(self) -> None:
        handler = HandlerDelegationWorkflow()
        workflow = DelegationWorkflowState(
            correlation_id=uuid4(), state=EnumDelegationState.COMPLETED
        )
        with pytest.raises(InvalidStateTransitionError):
            handler._advance(workflow, EnumDelegationState.RECEIVED)

    def test_failed_is_terminal(self) -> None:
        handler = HandlerDelegationWorkflow()
        workflow = DelegationWorkflowState(
            correlation_id=uuid4(), state=EnumDelegationState.FAILED
        )
        with pytest.raises(InvalidStateTransitionError):
            handler._advance(workflow, EnumDelegationState.RECEIVED)


# ---------------------------------------------------------------------------
# Tests: Multiple Concurrent Workflows
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestConcurrentWorkflows:
    """Test multiple workflows with different correlation_ids running concurrently."""

    def test_two_independent_workflows(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid1 = uuid4()
        cid2 = uuid4()

        # Start both
        handler.handle_delegation_request(_make_request(correlation_id=cid1))
        handler.handle_delegation_request(
            _make_request(correlation_id=cid2, task_type="document")
        )

        # Route cid1 only
        handler.handle_routing_decision(_make_routing_decision(cid1))
        assert handler.workflows[cid1].state == EnumDelegationState.ROUTED
        assert handler.workflows[cid2].state == EnumDelegationState.RECEIVED

        # Complete cid2 through the full flow
        handler.handle_routing_decision(
            _make_routing_decision(cid2, task_type="document")
        )
        handler.handle_inference_response(
            _make_inference_response(
                correlation_id=cid2,
                content='"""Docstring."""',
                model_used="qwen3-coder-30b",
            )
        )
        handler.handle_gate_result(_make_gate_result(cid2, passed=True))

        assert handler.workflows[cid2].state == EnumDelegationState.COMPLETED
        assert handler.workflows[cid1].state == EnumDelegationState.ROUTED


# ---------------------------------------------------------------------------
# Tests: Topic routing — ModelTaskDelegatedEvent carries topic field
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestTaskDelegatedEventTopicRouting:
    """OMN-13629: the orchestrator no longer emits the legacy compat event.

    The terminal collapsed to a single canonical ModelDelegationCompleted /
    ModelDelegationFailed emit. These
    tests prove the compat ModelTaskDelegatedEvent is NOT in the emitted output
    on either the pass or the fail path — the divergence-prone co-writer is gone.
    """

    def test_no_compat_event_on_gate_pass(self) -> None:
        from omnimarket.nodes.node_delegation_orchestrator.models.model_task_delegated_event import (
            ModelTaskDelegatedEvent,
        )

        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="def test_x(): pass")
        )
        events = handler.handle_gate_result(_make_gate_result(cid, passed=True))

        assert not any(isinstance(e, ModelTaskDelegatedEvent) for e in events)

    def test_no_compat_event_on_gate_fail(self) -> None:
        from omnimarket.nodes.node_delegation_orchestrator.models.model_task_delegated_event import (
            ModelTaskDelegatedEvent,
        )

        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(_make_routing_decision(cid))
        handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="I cannot help.")
        )
        events = handler.handle_gate_result(
            _make_gate_result(cid, passed=False, failure_reasons=("REFUSAL",))
        )

        assert not any(isinstance(e, ModelTaskDelegatedEvent) for e in events)


# ---------------------------------------------------------------------------
# Tests: Enum / Model basics
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestEnumDelegationState:
    """Test the delegation state enum."""

    def test_all_states_present(self) -> None:
        states = {s.value for s in EnumDelegationState}
        assert states == {
            "RECEIVED",
            "ROUTED",
            "EXECUTING",
            "INFERENCE_COMPLETED",
            "GATE_EVALUATED",
            "ESCALATING",
            "COMPLETED",
            "FAILED",
        }

    def test_str_enum(self) -> None:
        assert str(EnumDelegationState.RECEIVED) == "RECEIVED"


# ---------------------------------------------------------------------------
# Tests: Inference Error Escalation (OMN-12254)
# ---------------------------------------------------------------------------


def _make_routing_decision_with_tier(
    correlation_id: UUID,
    tier_name: str = "local",
    task_type: str = "test",
    max_tokens: int = 65536,
    selected_model: str = "qwen3-coder-30b",
) -> ModelRoutingDecision:
    from uuid import NAMESPACE_DNS, uuid5

    return ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type=task_type,
        selected_model=selected_model,
        selected_backend_id=uuid5(
            NAMESPACE_DNS, f"omninode.ai/backends/{tier_name}-coder"
        ),
        endpoint_url="http://192.168.86.201:8000",  # onex-allow-internal-ip OMN-10865 reason="delegation test fixture for local AIPC LLM endpoint"
        cost_tier="low",
        max_context_tokens=65536,
        # OMN-13345: contract-declared per-backend output ceiling.
        max_tokens=max_tokens,
        system_prompt="You are a test generation assistant.",
        rationale=f"Task 'test' routed via tier '{tier_name}'.",
        tier_name=tier_name,
    )


def _make_error_inference_response(
    correlation_id: UUID,
    error_message: str = "401 Unauthorized: missing API key",
) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=correlation_id,
        content="",
        model_used="qwen3-coder-30b",
        latency_ms=50,
        error_message=error_message,
    )


@pytest.mark.unit
class TestInferenceErrorEscalation:
    """Auth/infra inference errors should trigger tier escalation, not terminal FAILED."""

    @pytest.fixture(autouse=True)
    def _routable_higher_tier(self, frontier_unconfigured_bifrost: None) -> None:
        """Bind a bifrost config where local+cheap_cloud are routable so the
        task-aware escalation path (OMN-12939) can advance to the next tier."""

    def test_auth_error_triggers_escalation_to_next_tier(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )

        intents = handler.handle_inference_response(
            _make_error_inference_response(
                cid, error_message="401 Unauthorized: missing API key"
            )
        )

        # Should emit a routing intent for next tier, not a failure event,
        # alongside the typed escalation proof (OMN-13140).
        routing_intents = [e for e in intents if isinstance(e, ModelRoutingIntent)]
        assert len(routing_intents) == 1
        assert routing_intents[0].min_tier_name is not None
        assert not any(isinstance(e, ModelDelegationResult) for e in intents)
        escalations = [
            e
            for e in intents
            if isinstance(e, ModelLlmDelegationEscalationTriggeredEvent)
        ]
        assert len(escalations) == 1
        assert handler.workflows[cid].state == EnumDelegationState.ROUTED
        assert handler.workflows[cid].escalation_count == 1

    @pytest.mark.parametrize(
        "error_message",
        [
            "API returned empty message content",
            "API returned empty choices array",
            "provider timed out",
        ],
    )
    def test_no_answer_moves_to_the_next_rung(
        self,
        error_message: str,
    ) -> None:
        """No answer is a rung failure; another model can still answer."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )

        events = handler.handle_inference_response(
            _make_error_inference_response(cid, error_message=error_message)
        )

        routing = [event for event in events if isinstance(event, ModelRoutingIntent)]
        assert len(routing) == 1
        assert routing[0].min_tier_name is not None
        assert not any(isinstance(event, ModelDelegationResult) for event in events)
        assert handler.workflows[cid].state == EnumDelegationState.ROUTED
        assert handler.workflows[cid].escalation_count == 1
        assert handler.workflows[cid].escalation_history[0].failure_reasons == (
            error_message,
        )

    @pytest.mark.parametrize(
        "error_message", ["API returned empty choices array", "provider timed out"]
    )
    def test_no_answer_stops_when_the_class_attempt_budget_is_spent(
        self, monkeypatch: pytest.MonkeyPatch, error_message: str
    ) -> None:
        from omnimarket.nodes.node_delegation_orchestrator.handlers import (
            handler_delegation_workflow as workflow_module,
        )

        monkeypatch.setattr(
            workflow_module, "resolve_task_class_max_escalations", lambda _: 0
        )
        monkeypatch.setattr(
            workflow_module, "sibling_backend_available_in_tier", lambda *_a, **_k: None
        )
        handler = HandlerDelegationWorkflow(workflows={})
        cid = uuid4()
        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )
        events = handler.handle_inference_response(
            _make_error_inference_response(cid, error_message)
        )
        assert not any(isinstance(event, ModelRoutingIntent) for event in events)
        failure = next(e for e in events if isinstance(e, ModelDelegationFailed))
        assert failure.terminal_failure_reason == "max_escalation_attempts_reached"
        assert handler.workflows[cid].escalation_count == 0

    def test_final_rate_limit_names_provider_quota_exhaustion(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A final 429 gets a typed cause only once escalation cannot continue."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="claude")
        )
        monkeypatch.setattr(
            handler,
            "_maybe_retry_sibling_backend",
            lambda *_args, **_kwargs: None,
        )

        events = handler.handle_inference_response(
            _make_error_inference_response(
                cid,
                error_message="429 RESOURCE_EXHAUSTED: provider quota exhausted",
            )
        )

        assert len(events) == 1
        terminal = events[0]
        assert isinstance(terminal, ModelDelegationFailed)
        assert terminal.terminal_failure_cause is (
            EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED
        )
        assert terminal.failure_reason.startswith("429 RESOURCE_EXHAUSTED")

    def test_final_non_rate_limit_failure_has_no_quota_cause(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="claude")
        )
        monkeypatch.setattr(
            handler,
            "_maybe_retry_sibling_backend",
            lambda *_args, **_kwargs: None,
        )

        events = handler.handle_inference_response(
            _make_error_inference_response(
                cid,
                error_message="503 provider unavailable",
            )
        )

        terminal = next(
            event for event in events if isinstance(event, ModelDelegationFailed)
        )
        assert terminal.terminal_failure_cause is None

    def test_inference_escalation_budget_comes_from_task_contract(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Refactor declares three escalations; the workflow must not substitute two."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        observed_budgets: list[int] = []

        handler.handle_delegation_request(
            _make_request(correlation_id=cid, task_type="refactor")
        )
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(
                cid,
                tier_name="cheap_cloud",
                task_type="refactor",
            )
        )
        monkeypatch.setattr(
            handler,
            "_maybe_retry_sibling_backend",
            lambda *_args, **_kwargs: None,
        )

        def _capture_decision(
            workflow: DelegationWorkflowState,
            *,
            max_escalation_attempts: int,
            excluded_tiers: frozenset[str],
            error_retryable: bool,
            non_retryable_reason: str,
            task_type: str | None,
            excluded_backend_refs: frozenset[str] = frozenset(),
            cause: object = None,
        ) -> ModelEscalationDecisionResult:
            del (
                workflow,
                excluded_tiers,
                error_retryable,
                non_retryable_reason,
                task_type,
                excluded_backend_refs,
                cause,
            )
            observed_budgets.append(max_escalation_attempts)
            return ModelEscalationDecisionResult(
                can_escalate=False,
                terminal_failure_reason="fixture_terminal",
            )

        monkeypatch.setattr(handler, "_decide_escalation", _capture_decision)

        handler.handle_inference_response(
            _make_error_inference_response(cid, "429 Too Many Requests")
        )

        assert observed_budgets == [3]

    def test_quality_escalation_budget_comes_from_task_contract(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The quality and inference branches share the same contract authority."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        observed_budgets: list[int] = []

        handler.handle_delegation_request(
            _make_request(correlation_id=cid, task_type="refactor")
        )
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(
                cid,
                tier_name="cheap_cloud",
                task_type="refactor",
            )
        )
        handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="weak draft")
        )
        monkeypatch.setattr(
            handler,
            "_maybe_retry_local",
            lambda *_args, **_kwargs: None,
        )

        def _capture_decision(
            workflow: DelegationWorkflowState,
            *,
            max_escalation_attempts: int,
            excluded_tiers: frozenset[str],
            error_retryable: bool,
            non_retryable_reason: str,
            task_type: str | None,
            excluded_backend_refs: frozenset[str] = frozenset(),
            cause: object = None,
        ) -> ModelEscalationDecisionResult:
            del (
                workflow,
                excluded_tiers,
                error_retryable,
                non_retryable_reason,
                task_type,
                excluded_backend_refs,
                cause,
            )
            observed_budgets.append(max_escalation_attempts)
            return ModelEscalationDecisionResult(
                can_escalate=False,
                terminal_failure_reason="fixture_terminal",
            )

        monkeypatch.setattr(handler, "_decide_escalation", _capture_decision)

        handler.handle_gate_result(
            _make_gate_result(
                cid,
                passed=False,
                quality_score=0.5,
                failure_reasons=("TASK_MISMATCH: weak draft",),
            )
        )

        assert observed_budgets == [3]

    def test_length_truncation_escalates_to_longer_context_tier(self) -> None:
        """OMN-13140 GATE 1: finish_reason=length is a TRUNCATION (output budget
        hit), not a refusal. A longer-context successor can complete it, so the
        orchestrator escalates to the next tier instead of terminating, and the
        truncated attempt is recorded in escalation_history with its model."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )

        events = handler.handle_inference_response(
            _make_error_inference_response(
                cid, error_message="API response truncated: finish_reason=length"
            )
        )

        # Escalation, not terminal failure: a routing intent for the next tier.
        routing_intents = [e for e in events if isinstance(e, ModelRoutingIntent)]
        assert len(routing_intents) == 1
        assert routing_intents[0].min_tier_name is not None
        assert routing_intents[0].min_tier_name != "local"
        assert not any(isinstance(e, ModelDelegationResult) for e in events)

        workflow = handler.workflows[cid]
        assert workflow.state == EnumDelegationState.ROUTED
        assert workflow.escalation_count == 1

        # The truncated attempt's original model is captured in the trace, so the
        # original (local) and the escalated tier are both recoverable from history.
        assert len(workflow.escalation_history) == 1
        truncated_attempt = workflow.escalation_history[0]
        assert truncated_attempt.tier_name == "local"
        assert truncated_attempt.model_used == "qwen3-coder-30b"
        assert truncated_attempt.failure_reasons == (
            "API response truncated: finish_reason=length",
        )

    def test_late_inference_response_during_escalation_is_ignored(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )
        handler.handle_inference_response(
            _make_error_inference_response(cid, "timed out")
        )

        intents = handler.handle_inference_response(
            _make_inference_response(correlation_id=cid, content="late success")
        )

        assert intents == []
        assert handler.workflows[cid].state == EnumDelegationState.ROUTED
        assert handler.workflows[cid].routing_decision is None

    def test_escalation_history_captures_infra_failure(self) -> None:
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )
        handler.handle_inference_response(
            _make_error_inference_response(cid, "401 Unauthorized: missing API key")
        )

        history = handler.workflows[cid].escalation_history
        assert len(history) == 1
        assert history[0].tier_name == "local"
        assert "401" in history[0].failure_reasons[0]
        assert history[0].quality_score == 0.0
        assert history[0].fallback_recommended is True

    def test_escalated_tier_completes_successfully(self) -> None:
        """Full chain: local auth failure → escalate to cheap_cloud → pass gate."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        handler.handle_delegation_request(_make_request(correlation_id=cid))

        # First tier: local — auth error
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="local")
        )
        escalation_intents = handler.handle_inference_response(
            _make_error_inference_response(cid, "401 Unauthorized: missing API key")
        )
        assert isinstance(escalation_intents[0], ModelRoutingIntent)

        # Second tier: cheap_cloud — succeeds
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(
                cid, tier_name="cheap_cloud", selected_model="glm-4-flash"
            )
        )
        handler.handle_inference_response(
            _make_inference_response(
                correlation_id=cid,
                content="### ANSWER\ndef test_foo():\n    assert True",
                model_used="glm-4-flash",
            )
        )
        events = handler.handle_gate_result(
            _make_gate_result(cid, passed=True, quality_score=0.85)
        )

        assert handler.workflows[cid].state == EnumDelegationState.COMPLETED
        result_event = next(e for e in events if isinstance(e, ModelDelegationResult))
        assert isinstance(result_event, ModelDelegationCompleted)
        result: ModelDelegationResult = result_event
        assert result.quality_passed is True
        assert result.escalation_count == 1
        # OMN-16932: the history now records the rung that ANSWERED as well as
        # the one that was abandoned. Before, an accepted terminal named only
        # the rungs the ladder walked away from, so "which rung produced this
        # answer" was not in the event log at all.
        assert len(result.escalation_history) == 2
        assert result.escalation_history[0]["acceptance_decision"] == "climb"
        assert result.escalation_history[1]["acceptance_decision"] == "accept"
        assert result.escalation_history[1]["acceptance_reason"] == "quality_bar_met"
        assert result.escalation_history[1]["tier_name"] == "cheap_cloud"

    def test_auth_error_on_all_tiers_produces_terminal_failed(self) -> None:
        """When no more tiers available after infra error, emit terminal FAILED."""
        handler = HandlerDelegationWorkflow()
        cid = uuid4()

        # Start at the highest tier (claude) — no next tier exists.
        handler.handle_delegation_request(_make_request(correlation_id=cid))
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="claude")
        )

        intents = handler.handle_inference_response(
            _make_error_inference_response(cid, "401 Unauthorized: missing API key")
        )

        # OMN-13629: a single canonical FAILED terminal (no compat twin).
        assert len(intents) == 1
        failure_event = next(e for e in intents if isinstance(e, ModelDelegationResult))
        assert isinstance(failure_event, ModelDelegationFailed)
        assert handler.workflows[cid].state == EnumDelegationState.FAILED

        result: ModelDelegationResult = failure_event
        assert result.quality_passed is False
        assert "401" in result.failure_reason

    def test_max_escalation_attempts_reached_produces_terminal_failed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        register_local_secret: Callable[..., None],
    ) -> None:
        """After the task contract's escalation budget, emit terminal FAILED.

        OMN-13140: the `test` task class declares the closed tier_order
        [local, cheap_cloud, claude]. To exercise the max-escalation ceiling
        (2 real escalations) this test needs all three of those tiers routable;
        the autouse `frontier_unconfigured_bifrost` fixture leaves the claude-tier
        backend with an empty endpoint_url. We therefore bind a bifrost config
        where local, cheap_cloud, AND the claude-named HTTP ceiling backend carry
        resolvable `test` transports, so the chain escalates twice
        (local -> cheap_cloud -> claude) and the third attempt hits the escalation
        ceiling.

        OMN-13215/OMN-13351: the ceiling tier is the canonical HTTP cloud-gemini-2-5-flash
        backend (no shelled CLI; repointed off the dead Anthropic cloud-sonnet —
        llm.anthropic.api_key resolves to None in every lane). Routability requires
        its secret_ref (llm.gemini.api_key) to resolve, so the env-mapped secret is
        set. The synthetic ceiling backend_id MUST match the claude-tier backend_id
        in the real routing_tiers.yaml (cloud-gemini-2-5-flash), which is not overridden
        here.
        """
        from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
            handler_delegation_routing as routing,
        )

        from .conftest import BIFROST_FRONTIER_UNCONFIGURED

        # All three declared `test` tiers (local, cheap_cloud, claude) must be
        # routable so two real escalations (local -> cheap_cloud -> claude) occur
        # before the ceiling is reached. Reuse the shared frontier-unconfigured
        # bifrost shape, then add the HTTP cloud-gemini-2-5-flash ceiling backend (complete
        # verbatim URL + secret_ref) referenced by the claude tier in
        # routing_tiers.yaml.
        routing_rules_marker = "routing_rules:\n"
        ceiling_backend = (
            "  - backend_id: cloud-gemini-2-5-flash\n"
            "    provider: gemini\n"
            '    endpoint_url: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"\n'
            "    model_name: gemini-2.5-flash\n"
            "    secret_ref: llm.gemini.api_key\n"
            "    tier: claude\n"
            "    timeout_ms: 60000\n"
            "    capabilities: [code_generation, reasoning, test]\n"
        )
        assert routing_rules_marker in BIFROST_FRONTIER_UNCONFIGURED, (
            "expected shared fixture to contain routing_rules marker"
        )
        # Remove the empty-endpoint cloud-gemini-2-5-flash stub from the shared fixture so
        # the complete-URL ceiling backend is the single ceiling definition.
        base_contract = BIFROST_FRONTIER_UNCONFIGURED.replace(
            "      - backend_id: cloud-gemini-2-5-flash\n"
            '        endpoint_url: ""\n'
            "        model_name: gemini-2.5-flash\n"
            "        tier: frontier_api\n"
            "        timeout_ms: 60000\n"
            "        capabilities: [documentation]\n",
            "",
        )
        all_tiers_routable = base_contract.replace(
            routing_rules_marker, ceiling_backend + routing_rules_marker
        )
        contract_path = tmp_path / "all_tiers_routable.yaml"
        contract_path.write_text(all_tiers_routable)
        monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract_path))
        # OMN-18695: the provider credential lives in the local store now.
        register_local_secret("llm.gemini.api_key", "test-gemini-key")
        monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
        routing._load_bifrost_endpoints.cache_clear()

        handler = HandlerDelegationWorkflow()
        cid = uuid4()
        max_escalations = resolve_task_class_max_escalations("test")
        # OMN-16891: was ``assert max_escalations == 2``. The `test` class
        # gained a `cheap_frontier` rung (the free OpenRouter coder now carries
        # the whole code-class family), so its ladder is one longer and
        # max_escalations rose 2 -> 3. The literal was a fixture guard, never
        # the property under test — this asserts the property the test actually
        # depends on: that the ladder has room to be exhausted.
        assert max_escalations >= 2

        handler.handle_delegation_request(_make_request(correlation_id=cid))

        # Exhaust max attempts via successive infra errors, walking the class's
        # OWN declared ladder minus its ceiling (the ceiling is attempted below,
        # after max_escalations is reached).
        #
        # OMN-16891: this was hardcoded ``("local", "cheap_cloud")`` against a
        # comment asserting `test` tier_order is [local, cheap_cloud, claude].
        # That class now declares [local, cheap_frontier, cheap_cloud, claude]
        # — the free OpenRouter coder rung was inserted ahead of every metered
        # tier — so the literal under-ran the loop by one and IndexError'd.
        # Reading the ladder from the contract makes the fixture track the
        # ladder instead of restating a stale copy of it.
        declared_order = _task_class_tier_order("test")
        tiers_in_order = tuple(
            tier for tier in declared_order if tier != _CEILING_TIER_NAME
        )
        assert len(tiers_in_order) >= max_escalations, (
            f"ladder {declared_order} cannot supply {max_escalations} "
            "non-ceiling attempts"
        )
        for i in range(max_escalations):
            handler.handle_routing_decision(
                _make_routing_decision_with_tier(cid, tier_name=tiers_in_order[i])
            )
            result = handler.handle_inference_response(
                _make_error_inference_response(cid, f"502 Bad Gateway attempt {i + 1}")
            )
            # All but the last should escalate
            if i < max_escalations - 1:
                assert isinstance(result[0], ModelRoutingIntent), (
                    f"Expected escalation on attempt {i + 1}"
                )

        # Final tier attempt after max reached — must produce terminal failure
        handler.handle_routing_decision(
            _make_routing_decision_with_tier(cid, tier_name="claude")
        )
        final = handler.handle_inference_response(
            _make_error_inference_response(cid, "502 Bad Gateway final")
        )
        failure_event = next(e for e in final if isinstance(e, ModelDelegationResult))
        assert isinstance(failure_event, ModelDelegationFailed)
        assert handler.workflows[cid].state == EnumDelegationState.FAILED
        result_payload: ModelDelegationResult = failure_event
        assert (
            result_payload.terminal_failure_reason == "max_escalation_attempts_reached"
        )
