# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The routing decision for a tenant whose own connected machine serves a model (OMN-27803, OMN-28107)."""

from __future__ import annotations

from omnibase_core.models.delegation.wire import ModelDelegationRequest
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.routing.delegation_limits import output_timeout_ms
from omnimarket.handlers.routing.delegation_system_prompts import SYSTEM_PROMPTS
from omnimarket.inference.task_class_authority import withheld_delegation_refusal
from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.models.model_tenant_machine_model import (
    OWN_MACHINE_ROUTE,
    ModelTenantMachineModel,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    _backend_id_for_ref,
    _measure_request_size_band,
    resolve_task_class_dod_resolution,
)


def own_machine_decision(
    request: ModelDelegationRequest, *, machine: ModelTenantMachineModel
) -> ModelRoutingDecision:
    """The decision that sends ``request`` to ``machine`` and to nothing else.

    The machine's model is the only candidate, so no retry can move the request to a provider. The endpoint is not an
    HTTP address, because the cloud cannot call the machine: it asks for its work. The output budget is the request's
    and the time limit follows from it; a stored provider row says nothing about the tenant's own machine. A
    withheld task class is refused here as it is for every other route.
    """
    refusal = withheld_delegation_refusal(request.task_type)
    if refusal is not None:
        raise ProtocolConfigurationError(refusal)
    dod_resolution = resolve_task_class_dod_resolution(
        request.task_type, request.prompt
    )
    return ModelRoutingDecision(
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        selected_model=machine.model,
        model_candidates=(machine.model,),
        selected_backend_id=_backend_id_for_ref(
            f"{request.tenant_id}:{machine.runtime_id}"
        ),
        endpoint_url=f"{OWN_MACHINE_ROUTE}://{machine.runtime_id}",
        api_key_ref=None,
        extra_headers=None,
        cost_tier=OWN_MACHINE_ROUTE,
        max_context_tokens=request.max_tokens,
        timeout_ms=output_timeout_ms(request.max_tokens),
        max_tokens=request.max_tokens,
        system_prompt=SYSTEM_PROMPTS.get(
            request.task_type,
            f"You are a helpful assistant completing a {request.task_type} task.",
        ),
        rationale=(
            f"Task {request.task_type!r} goes to the tenant's own machine "
            f"{machine.runtime_id!r}, which serves {machine.model!r}."
        ),
        tier_name=TENANT_OVERLAY_TIER_NAME,
        selected_backend_ref=OWN_MACHINE_ROUTE,
        route=OWN_MACHINE_ROUTE,
        provider=machine.runtime_id,
        dod_deterministic=dod_resolution.deterministic,
        dod_heuristic=dod_resolution.heuristic,
        requested_shape=dod_resolution.requested_shape,
        dod_deterministic_source=dod_resolution.deterministic_source,
        dod_heuristic_source=dod_resolution.heuristic_source,
        size_band=_measure_request_size_band(request, request.task_type),
    )


__all__ = ["own_machine_decision"]
