# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay decision selects the model a tenant's own machine serves (OMN-27803 AC6).

``resolve_tenant_overlay`` picks the stored key's first model. A tenant that
holds a connected machine serving a model of its own must be routed to that
model, so the routing decision can be addressed to the machine; a tenant with
no such machine keeps the overlay's provider model exactly as before.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from omnibase_core.models.delegation.wire import ModelDelegationRequest

from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.tenant_overlay_decision import (
    build_tenant_overlay_decision,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_dod_resolution import (
    ModelDodResolution,
)
from omnimarket.protocols.protocol_user_runtime_models import (
    ProtocolTenantServedModels,
)

TENANT = "d562bf4a-a3f1-4016-8e33-7d4214f62fce"
PROVIDER_MODELS = ("provider-model-a", "provider-model-b")
OWN_MODEL = "tenant-own-model-x"


class _FakeServedModels:
    """A lookup answering the models the tenant's connected machines serve."""

    def __init__(self, served: dict[str, tuple[str, ...]]) -> None:
        self._served = served

    async def served_models(self, tenant_id: str | None) -> tuple[str, ...]:
        return self._served.get(tenant_id or "", ())


def _overlay() -> ModelTenantRoutingOverlayBackend:
    return ModelTenantRoutingOverlayBackend(
        tenant_id=TENANT,
        task_type="summarization",
        backend_id="byok-route",
        endpoint_url="https://provider.test/v1/chat/completions",
        model_name=PROVIDER_MODELS[0],
        models=PROVIDER_MODELS,
        provider="openrouter",
        secret_ref="tenant-key-ref",
    )


def _decide(lookup: ProtocolTenantServedModels | None) -> ModelRoutingDecision:
    served = asyncio.run(lookup.served_models(TENANT)) if lookup is not None else ()
    request = ModelDelegationRequest(
        correlation_id=uuid4(),
        prompt="p",
        task_type="summarization",
        tenant_id=TENANT,
        emitted_at=datetime.now(UTC),
    )
    return build_tenant_overlay_decision(
        request,
        task_type="summarization",
        overlay=_overlay(),
        estimated_tokens=10,
        dod_resolution=ModelDodResolution(),
        system_prompt="s",
        backend_id=uuid4(),
        tenant_served_models=served,
    )


def test_overlay_prefers_tenant_machine_model() -> None:
    decision = _decide(_FakeServedModels({TENANT: (OWN_MODEL,)}))
    assert decision.selected_model == OWN_MODEL
    assert decision.model_candidates[0] == OWN_MODEL
    assert set(PROVIDER_MODELS) <= set(decision.model_candidates)


def test_overlay_prefers_tenant_machine_model_none_keeps_provider_model() -> None:
    for lookup in (
        _FakeServedModels({}),
        _FakeServedModels({"other": (OWN_MODEL,)}),
        None,
    ):
        decision = _decide(lookup)
        assert decision.selected_model == PROVIDER_MODELS[0]
        assert decision.model_candidates == PROVIDER_MODELS


def test_overlay_prefers_tenant_machine_model_already_in_candidates_not_duplicated() -> (
    None
):
    decision = _decide(_FakeServedModels({TENANT: (PROVIDER_MODELS[1],)}))
    assert decision.selected_model == PROVIDER_MODELS[1]
    assert decision.model_candidates == (PROVIDER_MODELS[1], PROVIDER_MODELS[0])
