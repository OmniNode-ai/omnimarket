# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27504 AC6: the delegation receipt says why an empty or cut answer ended.

Each case drives the bus orchestrator to its terminal, hands that terminal to the
delegate-skill handler, and reads the serialized receipt back. The receipt states
the stop reason through fields it already carries (an attempt's ``finish_reason``
and ``failure_class``); ``stop_reason`` on the decoded attempt reads the two.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.enums.enum_delegation_stop_reason import EnumDelegationStopReason
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.inference.provider_finish_reason import TRUNCATED_RESPONSE_ERROR_MESSAGE
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as handler_module,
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

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

_BOUND_SECONDS = 60


def _routed(handler: HandlerDelegationWorkflow) -> UUID:
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Write unit tests for verify_registration.py",
            task_type="test",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="test",
            selected_model="model-under-test",
            selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/claude"),
            endpoint_url="http://model-under-test.invalid:8000",
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=65536,
            system_prompt="You are a test generation assistant.",
            rationale="Task 'test' routed via tier 'claude'.",
            tier_name="claude",
        )
    )
    return cid


def _no_further_rung(
    *_args: object, **_kwargs: object
) -> ModelEscalationDecisionResult:
    return ModelEscalationDecisionResult(
        can_escalate=False, terminal_failure_reason="fixture_no_higher_tier"
    )


def _response(cid: UUID, **fields: Any) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=cid, model_used="model-under-test", latency_ms=10, **fields
    )


class _FrozenDispatchPort:
    def __init__(self, result: dict[str, object]) -> None:
        self._result = result

    async def dispatch(self, **_kwargs: object) -> dict[str, object]:
        return dict(self._result)


def _receipt(events: list[Any], status: str) -> ModelDelegateSkillResponse:
    """The receipt a caller decodes from the orchestrator's terminal."""
    terminals = [
        e for e in events if getattr(e, "escalation_history", None) is not None
    ]
    assert len(terminals) == 1
    result = {**terminals[0].model_dump(mode="json"), "status": status}
    skill = HandlerDelegateSkill(dispatch_port=_FrozenDispatchPort(result))
    response = asyncio.run(
        skill.handle(
            ModelDelegateSkillRequest(
                prompt="say ok",
                task_type="test",
                source="external-client",
                correlation_id=uuid4(),
            )
        )
    )
    return type(response).model_validate_json(response.model_dump_json())


@pytest.fixture
def handler(monkeypatch: pytest.MonkeyPatch) -> HandlerDelegationWorkflow:
    workflow_handler = HandlerDelegationWorkflow(
        completion_bound_seconds=_BOUND_SECONDS
    )
    for retry in ("_maybe_retry_sibling_backend", "_maybe_retry_local"):
        monkeypatch.setattr(workflow_handler, retry, lambda *_a, **_k: None)
    monkeypatch.setattr(workflow_handler, "_decide_escalation", _no_further_rung)
    return workflow_handler


def test_a_cut_answer_says_max_tokens(handler: HandlerDelegationWorkflow) -> None:
    cid = _routed(handler)
    events = handler.handle_inference_response(
        _response(cid, content="", error_message=TRUNCATED_RESPONSE_ERROR_MESSAGE)
    )

    attempt = _receipt(events, "failed").attempts[-1]

    assert attempt.stop_reason is EnumDelegationStopReason.MAX_TOKENS


def test_a_finished_answer_says_end_turn(handler: HandlerDelegationWorkflow) -> None:
    cid = _routed(handler)
    handler.handle_inference_response(
        _response(
            cid,
            content="### ANSWER\ndef test_foo():\n    assert True",
            finish_reason=EnumProviderFinishReason.STOP,
        )
    )
    events = handler.handle_gate_result(
        ModelQualityGateResult(correlation_id=cid, passed=True, quality_score=0.95)
    )

    attempt = _receipt(events, "completed").attempts[-1]

    assert attempt.stop_reason is EnumDelegationStopReason.END_TURN


def test_a_call_that_timed_out_says_timeout(
    handler: HandlerDelegationWorkflow,
) -> None:
    cid = _routed(handler)
    events = handler.handle_inference_response(
        _response(cid, content="", error_message="Request timed out")
    )

    attempt = _receipt(events, "failed").attempts[-1]

    assert attempt.stop_reason is EnumDelegationStopReason.TIMEOUT


@pytest.mark.parametrize(
    "late",
    [
        {"content": "an answer nobody waited for"},
        {"content": "", "error_message": "503 Service Unavailable"},
    ],
    ids=["answered", "errored"],
)
def test_a_response_past_the_time_limit_says_timeout(
    handler: HandlerDelegationWorkflow,
    monkeypatch: pytest.MonkeyPatch,
    late: dict[str, str],
) -> None:
    """The run ran out of time, so the empty receipt names that, not the gate."""
    cid = _routed(handler)
    started = handler.workflows[cid].started_at_ns
    monkeypatch.setattr(
        handler_module.time,
        "time_ns",
        lambda: started + 2 * _BOUND_SECONDS * 1_000_000_000,
    )
    events = handler.handle_inference_response(_response(cid, **late))

    receipt = _receipt(events, "failed")

    assert receipt.response == ""
    attempt = receipt.attempts[-1]
    assert attempt.failure_class == "timeout"
    assert attempt.stop_reason is EnumDelegationStopReason.TIMEOUT
