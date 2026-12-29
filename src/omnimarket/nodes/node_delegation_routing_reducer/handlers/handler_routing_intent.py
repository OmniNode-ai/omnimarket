# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRoutingIntent: the routing handler the runtime builds from the reducer's contract (OMN-28105).

It reads the models the tenant's own connected machines serve from the gateway session events on the bus, through the
bus record reader the container holds, and gives them to the routing decision. A tenant with no connected machine, and a
runtime with no reader, get the decision they had before. When the request was not routed to a connected machine, the
machine that was away when it was routed is named in the decision's rationale.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Final

from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import (
    ModelDelegationRequest,
    ModelRoutingIntent,
)

from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
    load_bifrost_delegation_config,
)
from omnimarket.enums.enum_backend_placement_mode import EnumBackendPlacementMode
from omnimarket.handlers.routing.backend_placement import (
    ModelFallbackTierModel,
    load_bound_bifrost_placements,
    pick_spread_member,
    spread_groups,
    spread_weights,
)
from omnimarket.handlers.routing.endpoint_load_reader import skipping_silent
from omnimarket.handlers.routing.input_exclusion import bounded_members
from omnimarket.handlers.routing.routing_tiers_path import delegation_routing_block
from omnimarket.handlers.routing.spread_load_snapshot import read_spread_load_snapshot
from omnimarket.handlers.tenant_runtime_models import (
    container_tenant_runtime_models,
)
from omnimarket.inference.delegation_config_provenance import (
    resolve_bifrost_path_binding,
)
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.models.delegation.wire.model_token_limits import (
    DELEGATION_DEFAULT_MAX_TOKENS,
)
from omnimarket.models.model_tenant_machine_model import (
    OWN_MACHINE_AWAY_MARKER,
    ModelTenantMachineModel,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_tier_model import (
    ModelTierModel,
)
from omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider import (
    RoutingIntentDecider,
)
from omnimarket.protocols.protocol_user_runtime_models import (
    ProtocolTenantServedModels,
)

#: What a request that names no output limit reads as (the request model's own default).
_UNSET_REQUEST_MAX_TOKENS: Final[int] = int(
    ModelDelegationRequest.model_fields["max_tokens"].default
)


def shared_when_named() -> frozenset[str]:
    """The backend ids this node's contract shares when a run names them."""
    return frozenset(delegation_routing_block()["shared_when_named"])


@dataclass(frozen=True)
class _Served:
    endpoint_url: str
    model_name: str
    max_tokens: int


@dataclass(frozen=True)
class _Rung:
    name: str
    models: tuple[ModelTierModel, ...]


@skipping_silent
def _pick_member(
    tier_models: tuple[ModelTierModel, ...],
    task_type: str,
    estimated_tokens: int,
    exclude_backend_refs: frozenset[str],
    spread_peers: dict[str, tuple[str, ...]],
    member_weights: dict[str, float],
    spread_key: str,
    load_state: ModelEndpointLoadSnapshot | None,
) -> ModelTierModel | None:
    """The first member that can take the run, shared as the ladder shares a rung.

    ``skipping_silent`` is the ladder's own rule: a server that gives no answer is
    not taken by order while another member can be read.
    """
    first = next(
        (
            member
            for member in tier_models
            if member.backend_ref not in exclude_backend_refs
            and task_type in member.use_for
            and estimated_tokens <= member.max_context_tokens
        ),
        None,
    )
    if first is None:
        return None
    return pick_spread_member(
        first,
        tier_models,
        task_type,
        estimated_tokens,
        exclude_backend_refs,
        spread_peers,
        member_weights,
        spread_key,
        routable=lambda _ref: True,
        load=load_state,
    )


def member_for_named_rung(
    named: str,
    task_type: str,
    spread_key: str | None,
    prompt: str,
    *,
    tenant_id: str | None = None,
    excluded_backend_refs: frozenset[str] = frozenset(),
) -> str:
    """``named``, or the server of the same model picked for it (OMN-18925).

    The name is returned unchanged when the contract does not share it, the run
    has no spread key, the name is excluded, or no spread peer or stand-in serves
    its model. A peer that needs a credential or takes only a run that pins it is
    never picked. Load is read only when there is a server to pick. A server that
    gives no answer is left as an unnamed run leaves it.
    """
    if (
        spread_key is None
        or named in excluded_backend_refs
        or named not in shared_when_named()
    ):
        return named
    binding = resolve_bifrost_path_binding()
    backends = {
        backend.backend_id: backend
        for backend in load_bifrost_delegation_config(
            config_path=binding.contract_path, overlay_path=binding.overlay_path
        ).backends
    }
    served = backends.get(named)
    if served is None:
        return named
    placed = load_bound_bifrost_placements()
    peers = [
        entry
        for entry in placed
        if named in entry.placement.fallback_for
        and (backend := backends.get(entry.backend_id)) is not None
        and backend.model_name == served.model_name
        and backend.endpoint_url
        and not backend.api_key_ref
        and not backend.explicit_pin_only
    ]
    if not peers:
        return named
    selected = ModelTierModel(
        id=served.model_name,
        backend_ref=named,
        max_context_tokens=max(p.placement.max_context_tokens for p in peers),
        use_for=(task_type,),
    )
    members = [selected]
    for entry in peers:
        stands_in = entry.placement.mode is EnumBackendPlacementMode.FALLBACK
        member = ModelFallbackTierModel if stands_in else ModelTierModel
        members.append(
            member(
                **({"stands_in_for": named} if stands_in else {}),
                id=served.model_name,
                backend_ref=entry.backend_id,
                max_context_tokens=entry.placement.max_context_tokens,
                use_for=entry.placement.use_for or (task_type,),
            )
        )
    fitting = bounded_members(
        _Rung(peers[0].placement.tier, tuple(members)),
        prompt,
        {
            ref: _Served(b.endpoint_url or "", b.model_name or "", b.max_tokens)
            for ref, b in backends.items()
        },
    )
    picked = _pick_member(
        fitting,
        task_type,
        len(prompt) // 4,
        excluded_backend_refs,
        spread_groups(placed),
        spread_weights(placed),
        spread_key,
        load_state=read_spread_load_snapshot(tenant_id=tenant_id),
    )
    return named if picked is None else picked.backend_ref


class HandlerRoutingIntent(RoutingIntentDecider):
    """Reads the tenant's served models, then runs the routing decision with them."""

    def __init__(self, container: ModelONEXContainer) -> None:
        # Required, so the runtime injects its own container; an optional parameter would be left out.
        super().__init__()
        self._container = container
        self._served: ProtocolTenantServedModels | None = None

    async def handle(self, intent: ModelRoutingIntent) -> ModelRoutingDecision:
        """The routing decision for one request.

        A session topic that cannot be read raises: the tenant may hold a machine, and deciding without knowing would
        send its request to a provider silently.
        """
        machine = await self._tenant_machine(intent.payload.tenant_id)
        # The decision reads its overlay, quota and secret stores with blocking clients.
        decision = await asyncio.to_thread(
            self._decide_shared, intent, tenant_machine=machine
        )
        if (
            machine is None
            and intent.payload.tenant_id
            and self._served is not None
            and not intent.payload.backend_id
        ):
            away = await self._served.away_machine(intent.payload.tenant_id)
            if away is not None:
                said = (
                    f"{OWN_MACHINE_AWAY_MARKER}The connected machine {away!r} was away when this request "
                    "was routed, so another model answers it."
                )
                return decision.model_copy(
                    update={"rationale": decision.rationale + said}
                )
        return decision

    def decide(
        self,
        intent: ModelRoutingIntent,
        *,
        tenant_machine: ModelTenantMachineModel | None = None,
    ) -> ModelRoutingDecision:
        """The decision, a request that names no output limit read as the delegation default (OMN-18925).

        The tenant's own machine takes its budget from the request. The limit is read by value, because the routing
        intent's bus hop writes the record default out.
        """
        if intent.payload.max_tokens == _UNSET_REQUEST_MAX_TOKENS:
            payload = intent.payload.model_copy(
                update={"max_tokens": DELEGATION_DEFAULT_MAX_TOKENS}
            )
            intent = intent.model_copy(update={"payload": payload})
        return super().decide(intent, tenant_machine=tenant_machine)

    def _decide_shared(
        self,
        intent: ModelRoutingIntent,
        *,
        tenant_machine: ModelTenantMachineModel | None,
    ) -> ModelRoutingDecision:
        """The decision for a run, a shared backend it names picked by load first (OMN-18925)."""
        named = intent.payload.backend_id
        picked = (
            member_for_named_rung(
                named,
                intent.payload.task_type,
                str(intent.payload.correlation_id),
                intent.payload.prompt,
                tenant_id=intent.payload.tenant_id,
                excluded_backend_refs=frozenset(
                    getattr(intent, "excluded_backend_refs", ()) or ()
                ),
            )
            if named
            else named
        )
        if picked == named:
            return self.decide(intent, tenant_machine=tenant_machine)
        payload = intent.payload.model_copy(update={"backend_id": picked})
        decision = self.decide(
            intent.model_copy(update={"payload": payload}),
            tenant_machine=tenant_machine,
        )
        # A tenant's own overlay backend outranks a named one, so the pick is
        # reported only when it took the run.
        if decision.tier_name == TENANT_OVERLAY_TIER_NAME:
            return decision
        said = (
            f" Caller-named: backend_ref='{named}', taken by '{picked}', serving the "
            "same model."
        )
        return decision.model_copy(update={"rationale": decision.rationale + said})

    async def _tenant_machine(
        self, tenant_id: str | None
    ) -> ModelTenantMachineModel | None:
        if not tenant_id:
            return None
        if self._served is None:
            self._served = await container_tenant_runtime_models(self._container)
        return (
            None
            if self._served is None
            else await self._served.machine_model(tenant_id)
        )


__all__ = ["HandlerRoutingIntent", "member_for_named_rung", "shared_when_named"]
