# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rung whose key cannot be resolved is skipped to the next rung (OMN-26043).

Operator rulings 2026-11-28T21:48:49Z and 2026-11-28T21:54:27Z: a dead key must
not break the run, for any provider. The effect reports an unresolved secret as
an error response (``[ONEX_CORE_085_RESOURCE_NOT_FOUND] Failed to resolve secret
from Infisical``), the text the dev check runs c28 and c29 ended on. A house or
platform rung that answers so climbs to the next rung of the responder chain and
the attempt row records the failed call as a climb with its reason. A customer's
own-key route keeps its rule: it talks only to the provider the customer chose.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.models.delegation.llm_cost_routing.model_llm_delegation_escalation_triggered_event import (
    ModelLlmDelegationEscalationTriggeredEvent,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    delta,
    first_eligible_tier,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.tenant_overlay_decision import (
    build_tenant_overlay_decision,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_dod_resolution import (
    ModelDodResolution,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

TASK = "test"
URL = "https://openrouter.ai/api/v1/chat/completions"
BACKEND_REF = "byok-openrouter"
MODEL = "qwen/qwen3-coder"
UNRESOLVED = (
    "[ONEX_CORE_085_RESOURCE_NOT_FOUND] Failed to resolve secret from Infisical"
)
CUSTOMER_TENANT = "8044e4eb-0e41-4f94-ad61-ab63064f4198"
# A reference, not a secret.
CUSTOMER_REF = f"cred_{CUSTOMER_TENANT}_openrouter_c415560b" + "0" * 24


def _request(cid: UUID, tenant_id: str | None) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Write a test for a function that adds two numbers.",
        task_type=TASK,
        correlation_id=cid,
        emitted_at=datetime.now(UTC),
        tenant_id=tenant_id,
    )


def _overlay(
    tenant_id: str, secret_ref: str | None
) -> ModelTenantRoutingOverlayBackend:
    return ModelTenantRoutingOverlayBackend(
        tenant_id=tenant_id,
        task_type=TASK,
        backend_id=BACKEND_REF,
        provider="openrouter",
        endpoint_url=URL,
        model_name=MODEL,
        models=(MODEL,),
        secret_ref=secret_ref,
    )


def _overlay_route(
    cid: UUID, tenant_id: str, secret_ref: str | None
) -> ModelRoutingDecision:
    return build_tenant_overlay_decision(
        _request(cid, tenant_id),
        task_type=TASK,
        overlay=_overlay(tenant_id, secret_ref),
        estimated_tokens=10,
        dod_resolution=ModelDodResolution(),
        system_prompt="s",
        backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{BACKEND_REF}"),
    )


def _failed_call(cid: UUID, model: str) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=cid,
        content="",
        model_used=model,
        latency_ms=40,
        error_message=UNRESOLVED,
    )


def _drive(
    tenant_id: str | None, decision_for: Any
) -> tuple[HandlerDelegationWorkflow, UUID, list[Any]]:
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    handler.handle_delegation_request(_request(cid, tenant_id))
    decision = decision_for(cid)
    handler.handle_routing_decision(decision)
    events = list(
        handler.handle_inference_response(_failed_call(cid, decision.selected_model))
    )
    return handler, cid, events


def _assert_climbed_with_reason(
    handler: HandlerDelegationWorkflow, cid: UUID, events: list[Any]
) -> None:
    assert not [e for e in events if isinstance(e, ModelInferenceIntent)], (
        "the dead-key rung was re-issued instead of skipped"
    )
    assert not any(isinstance(e, ModelDelegationResult) for e in events), (
        "the dead key ended the delegation instead of moving to the next rung"
    )
    assert [e for e in events if isinstance(e, ModelRoutingIntent)], (
        "no next rung was asked for"
    )
    assert any(
        isinstance(e, ModelLlmDelegationEscalationTriggeredEvent) for e in events
    )
    workflow = handler.workflows[cid]
    assert workflow.escalation_count == 1
    row = workflow.escalation_history[-1]
    assert row.acceptance_decision is EnumDelegationAcceptanceDecision.CLIMB
    assert row.acceptance_reason is EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED
    assert UNRESOLVED in row.failure_reasons[0]


def test_a_house_overlay_rung_with_an_unresolved_secret_is_skipped_to_the_next_rung(
    frontier_unconfigured_bifrost: None,
) -> None:
    handler, cid, events = _drive(
        str(HOUSE_TENANT_UUID),
        lambda c: _overlay_route(c, str(HOUSE_TENANT_UUID), None),
    )
    _assert_climbed_with_reason(handler, cid, events)
    routing = next(e for e in events if isinstance(e, ModelRoutingIntent))
    assert routing.min_tier_name == first_eligible_tier(
        TASK, correlation_id=cid, prompt=_request(cid, None).prompt
    )


def test_a_platform_rung_with_an_unresolved_secret_is_skipped_to_the_next_rung(
    frontier_unconfigured_bifrost: None,
) -> None:
    handler, cid, events = _drive(None, lambda c: delta(_request(c, None)))
    _assert_climbed_with_reason(handler, cid, events)


def test_a_customer_own_key_route_with_an_unresolved_secret_still_fails_closed(
    frontier_unconfigured_bifrost: None,
) -> None:
    """Control: the customer's route never reaches another provider (INV-068)."""
    handler, cid, events = _drive(
        CUSTOMER_TENANT, lambda c: _overlay_route(c, CUSTOMER_TENANT, CUSTOMER_REF)
    )
    assert not [e for e in events if isinstance(e, ModelRoutingIntent)]
    assert handler.workflows[cid].escalation_count == 0
