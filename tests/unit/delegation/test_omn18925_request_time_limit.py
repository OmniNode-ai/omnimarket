# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A provider call never gets more time than the request has left (OMN-18925 AC5).

The provider time limit came only from the routed backend, so a request with
180 s declared could record a 300 s provider limit, and a later rung could start
after the caller had stopped waiting.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_delegation_operational_outcome import (
    EnumDelegationOperationalOutcome,
)
from omnibase_core.models.delegation.wire.model_delegation_failed import (
    ModelDelegationFailed,
)

from omnimarket.nodes.node_delegation_orchestrator.enums import EnumDelegationState
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

_ROUTED_TIMEOUT_MS = 300_000


def _request(*, limit_s: int | None, age_s: float) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Say hello.",
        task_type="document",
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC) - timedelta(seconds=age_s),
        requested_timeout_seconds=limit_s,
    )


def _decision(request: ModelDelegationRequest) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        selected_model="model-a",
        selected_backend_id=uuid4(),
        endpoint_url="http://model.invalid/v1/chat/completions",
        cost_tier="low",
        max_context_tokens=32768,
        max_tokens=2048,
        system_prompt="system",
        rationale="test",
        tier_name="local",
        timeout_ms=_ROUTED_TIMEOUT_MS,
    )


def _route(
    request: ModelDelegationRequest,
) -> tuple[HandlerDelegationWorkflow, list[object]]:
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(request)
    return handler, list(handler.handle_routing_decision(_decision(request)))


def _intent(events: list[object]) -> ModelInferenceIntent:
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    return intent


def test_provider_limit_is_no_longer_than_the_time_left() -> None:
    _, events = _route(_request(limit_s=180, age_s=60))

    timeout = _intent(events).timeout_seconds
    assert 100 < timeout <= 120


def test_provider_limit_is_not_raised_by_a_longer_request_limit() -> None:
    _, events = _route(_request(limit_s=900, age_s=0))

    assert _intent(events).timeout_seconds == _ROUTED_TIMEOUT_MS / 1000


def test_request_without_a_time_limit_keeps_the_routed_limit() -> None:
    _, events = _route(_request(limit_s=None, age_s=60))

    assert _intent(events).timeout_seconds == _ROUTED_TIMEOUT_MS / 1000


@pytest.mark.parametrize("age_s", [179.5, 181, 400])
def test_no_model_is_tried_once_the_limit_has_passed(age_s: float) -> None:
    request = _request(limit_s=180, age_s=age_s)
    handler, events = _route(request)

    assert not [e for e in events if isinstance(e, ModelInferenceIntent)]
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationFailed)]
    assert (
        terminal.operational_outcome
        == EnumDelegationOperationalOutcome.BOUNDARY_FAILURE
    )
    assert terminal.terminal_failure_reason == "delegation_request_time_passed"
    assert handler._workflows[request.correlation_id].state == (
        EnumDelegationState.FAILED
    )


def test_no_further_rung_starts_after_a_failed_call_ran_out_the_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The test install routes only one tier, so say a higher one is usable.
    monkeypatch.setattr(
        HandlerDelegationWorkflow,
        "_decide_escalation",
        lambda *_args, **_kwargs: SimpleNamespace(
            can_escalate=True,
            next_tier_name="cheap_cloud",
            terminal_failure_reason=None,
        ),
    )
    request = _request(limit_s=180, age_s=0)
    handler, events = _route(request)
    workflow = handler._workflows[request.correlation_id]
    assert workflow.request is not None
    # The first call uses up the whole limit and then fails.
    workflow.request = workflow.request.model_copy(
        update={"emitted_at": datetime.now(UTC) - timedelta(seconds=200)}
    )
    events = list(
        handler.handle_inference_response(
            ModelInferenceResponseData(
                correlation_id=request.correlation_id,
                inference_attempt_id=_intent(events).inference_attempt_id,
                content="",
                model_used="model-a",
                error_message="inference timeout after 180s",
            )
        )
    )
    (routing,) = [e for e in events if isinstance(e, ModelRoutingIntent)]
    assert routing.payload.correlation_id == request.correlation_id

    later = list(handler.handle_routing_decision(_decision(request)))

    assert not [e for e in later if isinstance(e, ModelInferenceIntent)]
    (terminal,) = [e for e in later if isinstance(e, ModelDelegationFailed)]
    assert terminal.operational_outcome == EnumDelegationOperationalOutcome.TIMEOUT
    assert terminal.attempts_count == 1
    assert terminal.model_used == "model-a"
    assert workflow.state == EnumDelegationState.FAILED
