# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-15808: a pinned lead rung survives its own miss, and refusals keep names.

A lead rung the caller did not pin is left out of the same-tier retry
(OMN-23329). One the caller pinned is the only backend the run may use, so it
stays routable. When routing then refuses a retry, the failed terminal still
names the checks the refused attempt failed. Both rules hold on the bus
orchestrator and on the in-process dispatch port.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.enums.enum_quality_rule_enforcement import (
    EnumQualityRuleEnforcement,
)
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.handlers.routing.pin_refusal import PIN_REFUSED_CODE
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import EnumDelegationState
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as hw,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_rung_route_escalation_omn23329 import (
    _Effect,
    _install,
    _run,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader", "_free_local_lead"),
]

_LEAD = "local-small"
_TASK = "summarization"
_ANSWER_TEXT = "the answer said ok"
_FAILED_CHECK = "WEAK_OUTPUT"


@pytest.fixture
def _free_local_lead(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hw, "is_free_tier", lambda tier: tier == "local")
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 2)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_a, **_k: None)
    monkeypatch.setattr(hw, "lead_backend_refs", lambda: frozenset({_LEAD}))


def _start(
    handler: HandlerDelegationWorkflow, cid: UUID, *, pin: str | None = None
) -> None:
    handler.handle_delegation_request(
        ModelDelegationRequest.model_validate(
            {
                "prompt": "Summarize: the build passed.",
                "task_type": _TASK,
                "correlation_id": cid,
                "emitted_at": datetime.now(UTC),
                "backend_id": pin,
            }
        )
    )


def _miss_on_lead(
    handler: HandlerDelegationWorkflow,
    cid: UUID,
    *,
    rule_evaluations: tuple[ModelQualityRuleEvaluation, ...] = (),
) -> ModelRoutingIntent:
    """Route to the lead rung, answer, and fail the gate; return the retry."""
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type=_TASK,
            selected_model="small-local-model-q4",
            selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/lead"),
            selected_backend_ref=_LEAD,
            endpoint_url="http://198.51.100.30:8110/v1/chat/completions",
            cost_tier="low",
            max_context_tokens=12000,
            max_tokens=512,
            system_prompt="You summarize.",
            rationale="Task routed via tier 'local'.",
            tier_name="local",
        )
    )
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="### ANSWER\nok",
            model_used="small-local-model-q4",
            latency_ms=42,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        )
    )
    intents = handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=False,
            quality_score=0.4,
            failure_reasons=(f"{_FAILED_CHECK}: {_ANSWER_TEXT}",),
            fallback_recommended=True,
            rule_evaluations=rule_evaluations,
        )
    )
    routing = [i for i in intents if isinstance(i, ModelRoutingIntent)]
    assert len(routing) == 1
    return routing[0]


def _refuse_routing(handler: HandlerDelegationWorkflow, cid: UUID) -> str:
    """Refuse the pending routing request; return the terminal's failure reason."""
    events = handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=cid,
            origin_topic=TOPIC_ID_ROUTING_REQUEST,
            failure_class="ValueError",
            failure_code=None,
            failure_reason=f"{PIN_REFUSED_CODE}: the pinned backend is not eligible",
            retryable=False,
        )
    )
    assert handler.workflows[cid].state == EnumDelegationState.FAILED
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationFailed)]
    assert terminal.failure_reason.startswith(f"{PIN_REFUSED_CODE}:")
    return terminal.failure_reason


def test_a_pinned_lead_is_not_excluded_after_its_quality_miss() -> None:
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    _start(handler, cid, pin=_LEAD)

    intent = _miss_on_lead(handler, cid)

    assert intent.min_tier_name == "local"
    assert _LEAD not in intent.excluded_backend_refs
    assert _LEAD not in handler.workflows[cid].transport_failed_backend_refs


def test_control_a_lead_pinned_elsewhere_is_still_excluded() -> None:
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    _start(handler, cid, pin="another-backend")

    assert _LEAD in _miss_on_lead(handler, cid).excluded_backend_refs


def test_a_routing_refusal_after_a_refused_attempt_names_its_failed_checks() -> None:
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    _start(handler, cid, pin=_LEAD)
    _miss_on_lead(handler, cid)

    reason = _refuse_routing(handler, cid)

    assert reason.endswith(f"; failed_checks={_FAILED_CHECK}")
    assert _ANSWER_TEXT not in reason


def test_a_routing_refusal_names_the_failed_rule_of_the_refused_attempt() -> None:
    """A recorded rule verdict names the check ahead of the reason category."""
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    _start(handler, cid, pin=_LEAD)
    _miss_on_lead(
        handler,
        cid,
        rule_evaluations=(
            ModelQualityRuleEvaluation(
                rule="concise",
                enforcement=EnumQualityRuleEnforcement.BLOCKING,
                passed=False,
                detail=_ANSWER_TEXT,
            ),
            ModelQualityRuleEvaluation(
                rule="accurate",
                enforcement=EnumQualityRuleEnforcement.BLOCKING,
                passed=True,
            ),
        ),
    )

    reason = _refuse_routing(handler, cid)

    assert reason.endswith("; failed_checks=concise")
    assert _ANSWER_TEXT not in reason


def test_control_a_routing_refusal_with_no_attempt_names_no_check() -> None:
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    _start(handler, cid, pin=_LEAD)

    assert "failed_checks=" not in _refuse_routing(handler, cid)


def test_in_process_a_pinned_lead_is_redrafted_on_itself_after_its_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One draft and the tier's two retries, all on the pin."""
    _install(monkeypatch, lead=frozenset({_LEAD}))
    effect = _Effect()

    result = _run(tmp_path, effect, backend_id=_LEAD)

    assert effect.calls == [_LEAD, _LEAD, _LEAD]
    assert result["terminal_failure_reason"] == "pinned_backend_failed"


def test_in_process_a_routing_refusal_names_the_refused_attempts_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry is refused at routing, here on a provider quota seen late."""
    _install(monkeypatch, lead=frozenset({_LEAD}))
    effect = _Effect()
    block = SimpleNamespace(
        disposition="quota_exhausted",
        provider_id="fixture-provider",
        blocked_until="2030-01-01T00:00:00Z",
        reason="window spent",
    )
    monkeypatch.setattr(
        port_mod,
        "quota_block_for_backend",
        lambda *_a, **_k: block if effect.calls else None,
    )

    result = _run(tmp_path, effect, backend_id=_LEAD)

    assert effect.calls == [_LEAD]
    reason = str(result["error_message"])
    assert "provider quota exhausted" in reason
    assert reason.endswith("; failed_checks=no_refusal,methodical_analysis")
    assert "I'm sorry" not in reason
    assert result["quality_gates_failed"] == [reason]
