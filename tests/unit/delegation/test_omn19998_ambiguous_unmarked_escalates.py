# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: an ambiguous unmarked deliverable climbs the chain, never fails the receipt.

The C16 delegation check receipt ended ``failed`` with ``no_higher_tier_available`` after the
stability tenant's one house route (``byok-openrouter``, ``qwen/qwen3.8-27b``) answered with
prose and no marker, which extraction refuses as ``ambiguous_unmarked_deliverable``. The house
route is one rung of the responder chain, so the refused answer moves to the next live tier. A
customer's own-key route talks only to the provider the customer chose and never leaves it.

The recorded reply is ``fixtures/omn19998_ambiguous_unmarked_reply/recorded_reply.json``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.config import get_settings
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
    _gate_result_with_output_refusal,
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
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.tenant_overlay_decision import (
    build_tenant_overlay_decision,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_dod_resolution import (
    ModelDodResolution,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "omn19998_ambiguous_unmarked_reply"
    / "recorded_reply.json"
)
URL = "https://openrouter.ai/api/v1/chat/completions"
LANE_TENANT = "5d1c3a0e-77b2-4c64-9a53-2f1e0b9c4d10"
CUSTOMER_TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"
# A reference, not a secret.
CUSTOMER_REF = f"cred_{CUSTOMER_TENANT}_openrouter_" + "0" * 32


def _recorded() -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(FIXTURE.read_text())
    return recorded


def _request(cid: UUID, tenant_id: str) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Summarize what the reasoning-preamble boundary rule changed.",
        task_type=_recorded()["task_type"],
        correlation_id=cid,
        max_tokens=512,
        emitted_at=datetime.now(UTC),
        tenant_id=tenant_id,
    )


def _drive_to_gate_refusal(
    tenant_id: str, secret_ref: str | None
) -> tuple[HandlerDelegationWorkflow, UUID, list[Any]]:
    recorded = _recorded()
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    handler.handle_delegation_request(_request(cid, tenant_id))
    overlay = ModelTenantRoutingOverlayBackend(
        tenant_id=tenant_id,
        task_type=recorded["task_type"],
        backend_id=recorded["route"],
        provider="openrouter",
        endpoint_url=URL,
        model_name=recorded["model"],
        models=(recorded["model"],),
        secret_ref=secret_ref,
    )
    decision = build_tenant_overlay_decision(
        _request(cid, tenant_id),
        task_type=recorded["task_type"],
        overlay=overlay,
        estimated_tokens=10,
        dod_resolution=ModelDodResolution(),
        system_prompt="s",
        backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{recorded['route']}"),
    )
    intents = handler.handle_routing_decision(decision)
    inference = next(i for i in intents if isinstance(i, ModelInferenceIntent))
    gate_intents = handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            inference_attempt_id=inference.inference_attempt_id,
            content=recorded["reply"],
            model_used=recorded["model"],
            llm_call_id="chatcmpl-test",
            latency_ms=1,
            prompt_tokens=64,
            completion_tokens=128,
            total_tokens=192,
        )
    )
    raw = HandlerQualityGateIntent().handle(gate_intents[0])
    refused = _gate_result_with_output_refusal(handler.workflows[cid], raw)
    assert not refused.passed
    assert any(recorded["gate_failure"] in r for r in refused.failure_reasons)
    return handler, cid, list(handler.handle_gate_result(refused))


@pytest.fixture
def lane_chain_tenant(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The settings store gives LANE_TENANT a lane chain; CUSTOMER_TENANT has none."""
    monkeypatch.setenv("ONEX_LANE_CHAIN_TENANT_IDS", LANE_TENANT)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_an_ambiguous_unmarked_lane_route_reply_climbs_to_the_next_tier(
    frontier_unconfigured_bifrost: None, lane_chain_tenant: None
) -> None:
    """RED at the base: the refused answer ended the receipt on the lane's one rung."""
    handler, cid, events = _drive_to_gate_refusal(LANE_TENANT, None)

    terminals = [e for e in events if isinstance(e, ModelDelegationResult)]
    assert not terminals, (
        f"the receipt ended {[t.terminal_failure_reason for t in terminals]} "
        "instead of climbing the chain"
    )
    assert len([e for e in events if isinstance(e, ModelRoutingIntent)]) == 1
    assert handler.workflows[cid].escalation_count == 1


def test_a_lane_tenant_the_store_does_not_list_ends_on_its_own_route(
    frontier_unconfigured_bifrost: None,
) -> None:
    """Control: with no chain declared, the same tenant is read as a customer's."""
    _, _, events = _drive_to_gate_refusal(LANE_TENANT, None)

    assert not [e for e in events if isinstance(e, ModelRoutingIntent)]


def test_an_ambiguous_unmarked_customer_route_reply_never_leaves_the_customers_provider(
    frontier_unconfigured_bifrost: None, lane_chain_tenant: None
) -> None:
    """Control: a customer's own-key session talks only to its chosen provider."""
    _, _, events = _drive_to_gate_refusal(CUSTOMER_TENANT, CUSTOMER_REF)

    assert not [e for e in events if isinstance(e, ModelRoutingIntent)]
