# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cancelled delegation starts no further attempt and ends in one terminal (OMN-28711)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_delegation_operational_outcome import (
    EnumDelegationOperationalOutcome,
)
from omnibase_core.models.delegation.wire.model_delegation_failed import (
    ModelDelegationFailed,
)

from omnimarket.models.delegation.wire.model_delegation_cancel_request import (
    ModelDelegationCancelRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import EnumDelegationState
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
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
from tests.unit.delegation.test_omn18925_request_time_limit import (
    _decision,
    _intent,
    _request,
    _route,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]


def _failed_response(correlation_id, intent) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=correlation_id,
        inference_attempt_id=intent.inference_attempt_id,
        content="",
        model_used="model-a",
        error_message="inference timeout after 180s",
    )


def _terminals(events: list[object]) -> list[ModelDelegationFailed]:
    return [e for e in events if isinstance(e, ModelDelegationFailed)]


def _starts(events: list[object]) -> list[object]:
    return [
        e for e in events if isinstance(e, ModelInferenceIntent | ModelRoutingIntent)
    ]


async def test_delegation_cancelled_starts_no_further_attempt_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A higher tier is usable, so an uncancelled failed call would escalate.
    monkeypatch.setattr(
        HandlerDelegationWorkflow,
        "_decide_escalation",
        lambda *_a, **_k: SimpleNamespace(
            can_escalate=True,
            next_tier_name="cheap_cloud",
            terminal_failure_reason=None,
        ),
    )
    request = _request(limit_s=None, age_s=0)
    handler, events = _route(request)
    intent = _intent(events)
    cancel = ModelDelegationCancelRequest(correlation_id=request.correlation_id)

    closed = list(await handler.handle(cancel))

    (terminal,) = _terminals(closed)
    assert terminal.terminal_failure_reason == "delegation_cancelled"
    assert "cancelled" in terminal.failure_reason
    assert not _starts(closed)
    assert handler._workflows[request.correlation_id].state == (
        EnumDelegationState.FAILED
    )
    later = [
        *handler.handle_inference_response(
            _failed_response(request.correlation_id, intent)
        ),
        *handler.handle_routing_decision(_decision(request)),
        *handler.handle_delegation_request(request),
        *await handler.handle(cancel),
    ]
    assert not _starts(later)
    assert not _terminals(later)


def test_delegation_cancelled_starts_no_further_attempt_before_routing() -> None:
    request = _request(limit_s=None, age_s=0)
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(request)

    closed = handler.handle_cancel_request(
        ModelDelegationCancelRequest(correlation_id=request.correlation_id)
    )

    (terminal,) = _terminals(closed)
    assert terminal.attempts_count == 0
    assert not _starts(list(handler.handle_routing_decision(_decision(request))))


def test_delegation_cancelled_starts_no_further_attempt_after_a_failed_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HandlerDelegationWorkflow,
        "_decide_escalation",
        lambda *_a, **_k: SimpleNamespace(
            can_escalate=True,
            next_tier_name="cheap_cloud",
            terminal_failure_reason=None,
        ),
    )
    request = _request(limit_s=None, age_s=0)
    handler, events = _route(request)
    handler.handle_inference_response(
        _failed_response(request.correlation_id, _intent(events))
    )

    (terminal,) = _terminals(
        handler.handle_cancel_request(
            ModelDelegationCancelRequest(correlation_id=request.correlation_id)
        )
    )

    assert terminal.operational_outcome == EnumDelegationOperationalOutcome.CANCELLED
    assert terminal.attempts_count == 1
    assert not _starts(list(handler.handle_routing_decision(_decision(request))))


def test_delegation_cancelled_starts_no_further_attempt_only_for_its_own_run() -> None:
    request = _request(limit_s=None, age_s=0)
    handler, _ = _route(request)
    workflow = handler._workflows[request.correlation_id]
    workflow.tenant_id = str(uuid4())

    assert not handler.handle_cancel_request(
        ModelDelegationCancelRequest(correlation_id=uuid4())
    )
    assert not handler.handle_cancel_request(
        ModelDelegationCancelRequest(
            correlation_id=request.correlation_id, tenant_id=str(uuid4())
        )
    )
    assert workflow.state == EnumDelegationState.ROUTED
