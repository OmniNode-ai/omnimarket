# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Routing selects the model a tenant's own machine serves (OMN-27803 AC6, OMN-28107).

A tenant that holds a connected machine serving a model is routed to that machine and that model, and to nothing else:
its stored provider key is no longer a candidate, because a request for the tenant's own machine never falls back to a
provider. A tenant with no such machine keeps its provider model exactly as before.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    ModelDelegationRequest,
    ModelRoutingIntent,
)

from omnimarket.handlers.routing.customer_key_terminus import CustomerKeyRefusedError
from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.models.model_tenant_machine_model import ModelTenantMachineModel
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider import (
    RoutingIntentDecider,
)

pytestmark = pytest.mark.usefixtures("stub_provider_quota_reader")

TENANT = "d562bf4a-a3f1-4016-8e33-7d4214f62fce"
PROVIDER_MODELS = ("provider-model-a", "provider-model-b")
MACHINE = ModelTenantMachineModel(runtime_id="edge-1", model="tenant-own-model-x")


def _overlay(secret_ref: str | None) -> ModelTenantRoutingOverlayBackend:
    return ModelTenantRoutingOverlayBackend(
        tenant_id=TENANT,
        task_type="research",
        backend_id="byok-route",
        endpoint_url="https://provider.test/v1/chat/completions",
        model_name=PROVIDER_MODELS[0],
        models=PROVIDER_MODELS,
        provider="openrouter",
        secret_ref=secret_ref,
        max_tokens=4096,
    )


def _decide(
    monkeypatch: pytest.MonkeyPatch,
    machine: ModelTenantMachineModel | None,
    *,
    overlay: ModelTenantRoutingOverlayBackend | None,
    backend_id: str | None = None,
) -> ModelRoutingDecision:
    request = ModelDelegationRequest(
        correlation_id=uuid4(),
        prompt="p",
        task_type="research",
        tenant_id=TENANT,
        backend_id=backend_id,
        emitted_at=datetime.now(UTC),
    )
    monkeypatch.setattr(
        routing_intent_decider, "resolve_tenant_overlay", lambda *_a, **_k: overlay
    )
    return RoutingIntentDecider().decide(
        ModelRoutingIntent(payload=request), tenant_machine=machine
    )


@pytest.mark.parametrize(
    "overlay",
    [_overlay("tenant-key-ref"), _overlay(None), None],
    ids=["key", "keyless-row", "no-row"],
)
def test_overlay_prefers_tenant_machine_model(
    monkeypatch: pytest.MonkeyPatch,
    overlay: ModelTenantRoutingOverlayBackend | None,
) -> None:
    decision = _decide(monkeypatch, MACHINE, overlay=overlay)
    assert decision.selected_model == MACHINE.model
    assert decision.model_candidates == (MACHINE.model,)
    assert (decision.route, decision.provider) == ("own-machine", "edge-1")
    assert decision.api_key_ref is None
    # Not an address anything can post to.
    assert not decision.endpoint_url.startswith("http")


def test_overlay_prefers_tenant_machine_model_none_keeps_provider_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decision = _decide(monkeypatch, None, overlay=_overlay("tenant-key-ref"))
    assert decision.selected_model == PROVIDER_MODELS[0]
    assert decision.model_candidates == PROVIDER_MODELS


def test_overlay_prefers_tenant_machine_model_none_without_a_key_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(CustomerKeyRefusedError):
        _decide(monkeypatch, None, overlay=None)


def test_overlay_prefers_tenant_machine_model_a_pinned_backend_is_the_callers_choice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decision = _decide(
        monkeypatch,
        MACHINE,
        overlay=_overlay("tenant-key-ref"),
        backend_id="byok-route",
    )
    assert decision.selected_model == PROVIDER_MODELS[0]


def test_overlay_prefers_tenant_machine_model_without_reading_the_provider_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tenant's own machine answers while its provider row cannot be read."""

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("the overlay store is down")

    monkeypatch.setattr(routing_intent_decider, "resolve_tenant_overlay", unreadable)
    request = ModelDelegationRequest(
        correlation_id=uuid4(),
        prompt="p",
        task_type="research",
        tenant_id=TENANT,
        emitted_at=datetime.now(UTC),
    )
    decision = RoutingIntentDecider().decide(
        ModelRoutingIntent(payload=request), tenant_machine=MACHINE
    )
    assert (decision.route, decision.provider) == ("own-machine", "edge-1")
