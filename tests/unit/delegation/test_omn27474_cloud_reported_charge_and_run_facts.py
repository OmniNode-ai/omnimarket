# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 r6: a cloud run is priced at the charge the provider reported, and its terminal names the run facts.

Read on dev.dash 2026-12-18: the one paid cloud run (an OpenRouter model, tier tenant_overlay) stored no cost and read
as unknown spend, while a local run of the same model reads its charge. Two links lost it:

* the effect boundary (HandlerInferenceIntent) read the reply's token counts and dropped ``usage.cost``, the charge
  OpenRouter states for every call (provider_usage_cost.provider_reported_cost, OMN-23756, already reads it
  on the local path);
* the orchestrator re-priced the call from tokens and a declared catalogue price, and a model with no declared price
  booked 0.0 / no_cost_model, which the dashboards read as unknown spend.

Pricing decision (2026-12-19): on the customer-key tier a positive
provider-reported charge is the run's measured price, ahead of the declared catalogue price; no charge leaves the
existing pricing unchanged, and a reported 0 is not treated as a measured $0 (Jonah's TI6: $0 is measured only on a
route declared free or local).

The same terminal now names the run facts the runs table already stores for a local run: run time, queue wait,
serving backend and host (requested model stays absent: the cloud request names none).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    EnumDelegationContentVerdict,
    EnumDelegationOperationalOutcome,
    ModelDelegationRequest,
)

from omnimarket.handlers.routing.byok_provider_backends import load_byok_plan_catalog
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    DelegationWorkflowState,
    HandlerDelegationWorkflow,
    TerminalEmissionInputs,
    _record_inference_response,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.tenant_overlay_decision import (
    build_tenant_overlay_decision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    ModelProjectionTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _measure_actual_cost,
)
from omnimarket.pricing import build_premium_counterfactual
from tests.unit.delegation.test_omn18265_provider_error_in_200_body import (
    OPENROUTER_URL,
    _bind_transport,
    _intent,
)

_PAID_MODEL = "example-vendor/paid-model"  # no declared catalogue price
_BACKEND_REF = "byok-openrouter"
_PROMPT_TOKENS = 300
_COMPLETION_TOKENS = 200
_CHARGE = Decimal("0.0042137")


def _ok_body(**usage: Any) -> dict[str, Any]:
    return {
        "id": "gen-omn27474",
        "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, **usage},
    }


# --------------------------------------------------------------------------
# The effect boundary keeps the provider's own charge
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_the_boundary_carries_the_charge_openrouter_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _bind_transport(monkeypatch, _ok_body(cost=0.0042137))
    response = HandlerInferenceIntent().handle(_intent())
    assert transport.requests == [OPENROUTER_URL]
    assert response.content == "OK"
    assert response.provider_reported_cost_usd == _CHARGE


@pytest.mark.unit
@pytest.mark.parametrize(
    "usage", [{}, {"cost": None}, {"cost": -0.01}, {"cost": "n/a"}, {"cost": True}]
)
def test_no_usable_charge_stays_absent_never_zero(
    monkeypatch: pytest.MonkeyPatch, usage: dict[str, Any]
) -> None:
    _bind_transport(monkeypatch, _ok_body(**usage))
    response = HandlerInferenceIntent().handle(_intent())
    assert response.content == "OK"  # control: the call itself succeeded
    assert response.provider_reported_cost_usd is None
    assert "provider_reported_cost_usd" not in response.model_dump(mode="json")


# --------------------------------------------------------------------------
# The orchestrator prices a customer-key call at that charge
# --------------------------------------------------------------------------


def _measure(**overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "tier_name": TENANT_OVERLAY_TIER_NAME,
        "prompt_tokens": _PROMPT_TOKENS,
        "completion_tokens": _COMPLETION_TOKENS,
        "premium_counterfactual": build_premium_counterfactual(
            prompt_tokens=_PROMPT_TOKENS, completion_tokens=_COMPLETION_TOKENS
        ),
        "endpoint_url": OPENROUTER_URL,
        "model_id": _PAID_MODEL,
    }
    kwargs.update(overrides)
    return HandlerDelegationWorkflow._measure_terminal_cost(**kwargs)


def _a_declared_priced_route() -> tuple[str, str]:
    """An endpoint and model the BYOK catalogue declares a positive price for, read from the catalogue."""
    for backend in load_byok_plan_catalog().values():
        declared = (
            (backend.pricing,) if backend.pricing is not None else ()
        ) + backend.model_prices
        for price in declared:
            if backend.endpoint_url and (
                price.input_per_1m_usd > 0 or price.output_per_1m_usd > 0
            ):
                return backend.endpoint_url, price.model_name
    raise AssertionError("the BYOK catalogue declares no priced model")


@pytest.mark.unit
def test_a_reported_charge_prices_a_model_with_no_declared_price() -> None:
    unpriced = _measure()
    assert unpriced.cash_cost_usd == 0.0  # control: today it is unpriced
    assert unpriced.cost_measurement_source == "no_cost_model"
    priced = _measure(reported_cost_usd=_CHARGE)
    assert priced.cash_cost_usd == pytest.approx(float(_CHARGE))
    assert priced.cost_measurement_source == "metered"
    assert priced.cost_tier_type == "metered"
    assert priced.cost_tier_name == TENANT_OVERLAY_TIER_NAME


@pytest.mark.unit
def test_a_reported_charge_beats_the_declared_catalogue_price() -> None:
    endpoint, model = _a_declared_priced_route()
    declared = _measure(endpoint_url=endpoint, model_id=model)
    assert declared.cash_cost_usd > 0.0  # control: the catalogue prices this one
    reported = _measure(
        endpoint_url=endpoint, model_id=model, reported_cost_usd=_CHARGE
    )
    assert reported.cash_cost_usd == pytest.approx(float(_CHARGE))
    assert reported.cash_cost_usd != pytest.approx(declared.cash_cost_usd)


@pytest.mark.unit
def test_a_reported_zero_is_not_a_measured_zero() -> None:
    """TI6: $0 is measured only on a route declared free or local."""
    assert _measure(reported_cost_usd=Decimal("0")) == _measure()


@pytest.mark.unit
def test_a_house_tier_keeps_its_registry_price() -> None:
    local = _measure(tier_name="local", reported_cost_usd=_CHARGE)
    assert local == _measure(tier_name="local")


def _overlay_decision() -> Any:
    from omnimarket.nodes.node_delegation_routing_reducer.models.model_dod_resolution import (
        ModelDodResolution,
    )

    overlay = ModelTenantRoutingOverlayBackend(
        tenant_id="a0ea038d-8538-494c-b004-4ceaf9677fac",
        task_type="summarization",
        backend_id=_BACKEND_REF,
        endpoint_url=OPENROUTER_URL,
        model_name=_PAID_MODEL,
        models=(_PAID_MODEL,),
        provider="openrouter",
        secret_ref="tenant-credential-ref",
    )
    return build_tenant_overlay_decision(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            task_type="summarization",
            prompt="x" * 100,
            emitted_at=datetime.now(tz=UTC),
            tenant_id="a0ea038d-8538-494c-b004-4ceaf9677fac",
        ),
        task_type="summarization",
        overlay=overlay,
        estimated_tokens=500,
        dod_resolution=ModelDodResolution(),
        system_prompt="",
        backend_id=uuid4(),
    )


def _workflow(
    *, charge: Decimal | None, emitted_ago_s: float, started_ago_s: float
) -> DelegationWorkflowState:
    decision = _overlay_decision()
    now = datetime.now(tz=UTC)
    workflow = DelegationWorkflowState(
        correlation_id=decision.correlation_id,
        routing_decision=decision,
        current_tier_name=TENANT_OVERLAY_TIER_NAME,
        request=ModelDelegationRequest(
            correlation_id=decision.correlation_id,
            task_type="summarization",
            prompt="x" * 100,
            emitted_at=now - timedelta(seconds=emitted_ago_s),
            tenant_id="a0ea038d-8538-494c-b004-4ceaf9677fac",
        ),
    )
    workflow.started_at_ns = time.time_ns() - int(started_ago_s * 1e9)
    _record_inference_response(
        workflow,
        ModelInferenceResponseData(
            correlation_id=decision.correlation_id,
            content="a one sentence summary",
            model_used=_PAID_MODEL,
            prompt_tokens=_PROMPT_TOKENS,
            completion_tokens=_COMPLETION_TOKENS,
            total_tokens=_PROMPT_TOKENS + _COMPLETION_TOKENS,
            provider_reported_cost_usd=charge,
        ),
    )
    return workflow


@pytest.mark.unit
def test_the_recorded_response_keeps_its_charge_on_the_workflow() -> None:
    assert (
        _workflow(
            charge=_CHARGE, emitted_ago_s=1, started_ago_s=1
        ).inference_provider_reported_cost_usd
        == _CHARGE
    )
    assert (
        _workflow(
            charge=None, emitted_ago_s=1, started_ago_s=1
        ).inference_provider_reported_cost_usd
        is None
    )


@pytest.mark.unit
def test_an_escalated_attempt_is_priced_at_its_reported_charge() -> None:
    from omnimarket.enums.enum_delegation_acceptance import (
        EnumDelegationAcceptanceDecision,
        EnumDelegationAcceptanceReason,
    )
    from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
        ModelDelegationEscalationAttempt,
    )

    workflow = _workflow(charge=_CHARGE, emitted_ago_s=1, started_ago_s=1)
    decision = workflow.routing_decision
    assert decision is not None
    attempt = ModelDelegationEscalationAttempt(
        tier_name=TENANT_OVERLAY_TIER_NAME,
        model_used=_PAID_MODEL,
        quality_score=0.0,
        latency_ms=10,
        fallback_recommended=True,
        attempted_at=datetime.now(UTC),
        acceptance_decision=EnumDelegationAcceptanceDecision.CLIMB,
        acceptance_reason=EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED,
        routing_decision_id=decision.selected_backend_id,
    )
    cost = HandlerDelegationWorkflow()._record_escalation_attempt(
        workflow,
        attempt,
        prompt_tokens=_PROMPT_TOKENS,
        completion_tokens=_COMPLETION_TOKENS,
    )
    assert cost == pytest.approx(float(_CHARGE))
    assert workflow.escalation_history[-1].cost_usd == pytest.approx(float(_CHARGE))


def _inputs(correlation_id: Any, *, model: str = _PAID_MODEL) -> TerminalEmissionInputs:
    return TerminalEmissionInputs(
        completed=True,
        correlation_id=correlation_id,
        task_type="summarization",
        model_used=model,
        endpoint_url=OPENROUTER_URL,
        content="a one sentence summary",
        quality_passed=True,
        quality_score=1.0,
        operational_outcome=EnumDelegationOperationalOutcome.COMPLETED,
        content_verdict=EnumDelegationContentVerdict.USABLE,
        latency_ms=900,
        prompt_tokens=_PROMPT_TOKENS,
        completion_tokens=_COMPLETION_TOKENS,
        total_tokens=_PROMPT_TOKENS + _COMPLETION_TOKENS,
        fallback_to_claude=False,
        failure_reason="",
        tokens_to_compliance=0,
        compliance_attempts=1,
        cost_tier_name=TENANT_OVERLAY_TIER_NAME,
        premium_counterfactual=build_premium_counterfactual(
            prompt_tokens=_PROMPT_TOKENS, completion_tokens=_COMPLETION_TOKENS
        ),
        escalation_count=0,
        escalation_history=(),
        terminal_failure_reason=None,
        routing_tiers_hash=None,
        escalation_config_hash=None,
        attempts_count=1,
        model_name=model,
        session_id=None,
        quality_gates_checked=[],
        quality_gates_failed=[],
        llm_call_id="gen-omn27474",
        context_pack_hash="",
    )


def _terminal(
    workflow: DelegationWorkflowState | None, **kw: Any
) -> ModelDelegationResult:
    cid = workflow.correlation_id if workflow is not None else uuid4()
    handler = HandlerDelegationWorkflow(
        workflows={cid: workflow} if workflow is not None else {}
    )
    events = handler._emit_terminal(_inputs(cid, **kw))
    return next(e for e in events if isinstance(e, ModelDelegationResult))


def _stored(terminal: ModelDelegationResult) -> tuple[dict[str, Any], Any]:
    converted = _canonical_result_to_task_delegated_payload(
        terminal.model_dump(mode="json")
    )
    return converted, _measure_actual_cost(
        ModelProjectionTaskDelegatedEvent.model_validate(converted)
    )


@pytest.mark.unit
def test_the_terminal_and_the_stored_row_carry_the_reported_charge() -> None:
    terminal = _terminal(_workflow(charge=_CHARGE, emitted_ago_s=1, started_ago_s=1))
    assert terminal.final_attempt_cost == pytest.approx(float(_CHARGE))
    assert terminal.cumulative_attempt_cost == pytest.approx(float(_CHARGE))
    _, measured = _stored(terminal)
    assert measured.cost_usd == pytest.approx(float(_CHARGE))


@pytest.mark.unit
def test_a_charge_from_another_call_does_not_price_the_terminal() -> None:
    """The charge belongs to the recorded call; a terminal for a different model is not priced with it."""
    terminal = _terminal(
        _workflow(charge=_CHARGE, emitted_ago_s=1, started_ago_s=1),
        model="example-vendor/other-model",
    )
    assert terminal.final_attempt_cost == 0.0
    # control: the same workflow and its own model is priced
    assert (
        _terminal(
            _workflow(charge=_CHARGE, emitted_ago_s=1, started_ago_s=1)
        ).final_attempt_cost
        > 0.0
    )


# --------------------------------------------------------------------------
# The terminal names the run facts the runs table stores
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_the_terminal_names_run_time_queue_wait_backend_and_host() -> None:
    terminal = _terminal(_workflow(charge=None, emitted_ago_s=2.5, started_ago_s=2.0))
    assert terminal.execution_duration_ms is not None
    assert 1900 <= terminal.execution_duration_ms <= 10000
    assert terminal.queue_wait_ms is not None
    assert 400 <= terminal.queue_wait_ms <= 700
    assert terminal.backend_id == _BACKEND_REF
    assert terminal.host == "openrouter.ai"
    assert terminal.requested_model is None
    converted, _ = _stored(terminal)
    assert converted["execution_ms"] == terminal.execution_duration_ms
    assert converted["queue_wait_ms"] == terminal.queue_wait_ms
    assert converted["backend_id"] == _BACKEND_REF
    assert converted["host"] == "openrouter.ai"


@pytest.mark.unit
def test_a_request_stamped_after_the_start_reads_a_zero_wait_not_a_negative_one() -> (
    None
):
    """Clock skew between hosts: the local path clamps the same way."""
    terminal = _terminal(_workflow(charge=None, emitted_ago_s=-3.0, started_ago_s=1.0))
    assert terminal.queue_wait_ms == 0


@pytest.mark.unit
def test_a_terminal_with_no_workflow_state_names_none_of_them() -> None:
    """Unchanged bytes for every terminal built without the workflow (tests, replays)."""
    dumped = _terminal(None).model_dump(mode="json")
    for key in (
        "execution_duration_ms",
        "queue_wait_ms",
        "backend_id",
        "host",
        "requested_model",
    ):
        assert key not in dumped
