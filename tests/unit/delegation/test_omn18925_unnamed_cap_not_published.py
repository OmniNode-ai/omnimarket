# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A function generation request is published without an output limit (OMN-18925).

Function generation names none, so the route's limit is the one the provider
call is held to.

Exemplar: tests/unit/delegation/test_omn18925_request_time_limit.py, which
drives the workflow handler from a request to its inference intent.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import ModelRoutingIntent
from pydantic import ValidationError

from omnimarket.handlers.routing.delegation_limits import output_timeout_ms
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest as ModelGenerationDelegationRequest,
)
from omnimarket.models.delegation.wire.model_token_limits import (
    DELEGATION_DEFAULT_MAX_TOKENS,
)
from omnimarket.models.model_tenant_machine_model import (
    OWN_MACHINE_ROUTE,
    ModelTenantMachineModel,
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
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_routing_intent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers.handler_function_generation_orchestrator import (
    _declared,
)
from omnimarket.nodes.node_function_generation_orchestrator.models.model_published_events import (
    DelegationRequest,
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


def _published_class(**named: Any) -> DelegationRequest:
    return DelegationRequest(
        prompt="Write the function.",
        task_type="code_generation",
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC),
        **named,
    )


def test_the_published_class_built_with_no_limit_reads_as_the_default() -> None:
    built = _published_class()

    assert built.max_tokens == DELEGATION_DEFAULT_MAX_TOKENS
    assert "max_tokens" not in json.loads(built.model_dump_json())


@pytest.mark.parametrize("limit", [0, -1])
def test_the_published_class_refuses_a_limit_that_is_not_positive(limit: int) -> None:
    with pytest.raises(ValidationError, match="max_tokens"):
        _published_class(max_tokens=limit)


@pytest.mark.parametrize(
    ("named", "held_to"),
    [({}, DELEGATION_DEFAULT_MAX_TOKENS), ({"max_tokens": 3000}, 3000)],
    ids=["no-limit-named", "limit-named"],
)
def test_a_generation_request_on_the_tenants_own_machine(
    named: dict[str, int], held_to: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That route has no limit of its own, so the request's limit is the budget."""
    machine = ModelTenantMachineModel(runtime_id="edge-1", model="model-b")

    class _Served:
        async def machine_model(self, tenant_id: str) -> ModelTenantMachineModel:
            return machine

    async def served(container: object) -> _Served:
        return _Served()

    monkeypatch.setattr(
        handler_routing_intent, "container_tenant_runtime_models", served
    )
    request = ModelDelegationRequest.model_validate(
        _sent_by_generation(_generation_emission(**named))
    ).model_copy(update={"tenant_id": "d562bf4a-a3f1-4016-8e33-7d4214f62fce"})
    handler = HandlerDelegationWorkflow(workflows={})
    (routing,) = handler.handle_delegation_request(request)
    router = handler_routing_intent.HandlerRoutingIntent(ModelONEXContainer())
    # Over the bus, where a field left off is written out as the record default.
    decision = asyncio.run(
        router.handle(ModelRoutingIntent.model_validate_json(routing.model_dump_json()))
    )
    (intent,) = [
        e
        for e in handler.handle_routing_decision(decision)
        if isinstance(e, ModelInferenceIntent)
    ]

    assert decision.route == OWN_MACHINE_ROUTE
    assert intent.max_tokens == held_to
    assert decision.max_context_tokens == held_to
    assert decision.timeout_ms == output_timeout_ms(held_to)
