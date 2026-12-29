# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A function generation request is published without an output limit (OMN-18925).

Function generation names none, so the route's limit is the one the provider
call is held to.

Exemplar: tests/unit/delegation/test_omn18925_request_time_limit.py, which
drives the workflow handler from a request to its inference intent.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest as ModelGenerationDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers.handler_function_generation_orchestrator import (
    _declared,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

_ROUTE_CEILING = 40000


def _generation_emission(**named: Any) -> ModelGenerationDelegationRequest:
    return ModelGenerationDelegationRequest(
        prompt="Write the function.",
        task_type="code_generation",
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC),
        **named,
    )


def _sent_by_generation(emission: ModelGenerationDelegationRequest) -> dict[str, Any]:
    """The payload the runtime publishes, after the emission crossed the state event."""
    reloaded = ModelGenerationDelegationRequest.model_validate_json(
        emission.model_dump_json()
    )
    return json.loads(_declared(reloaded).model_dump_json())


def _provider_limit(payload: dict[str, Any]) -> int:
    request = ModelDelegationRequest.model_validate(payload)
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(request)
    events = handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=request.correlation_id,
            task_type=request.task_type,
            selected_model="model-a",
            selected_backend_id=uuid4(),
            endpoint_url="http://model.invalid/v1/chat/completions",
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=_ROUTE_CEILING,
            system_prompt="system",
            rationale="test",
            tier_name="local",
            timeout_ms=300_000,
        )
    )
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    return intent.max_tokens


def test_a_generation_request_is_held_to_the_route_limit() -> None:
    payload = _sent_by_generation(_generation_emission())

    assert "max_tokens" not in payload
    assert _provider_limit(payload) == _ROUTE_CEILING


def test_a_generation_request_keeps_a_limit_that_is_not_the_default() -> None:
    payload = _sent_by_generation(_generation_emission(max_tokens=3000))

    assert payload["max_tokens"] == 3000
    assert _provider_limit(payload) == 3000
