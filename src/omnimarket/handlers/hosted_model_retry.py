# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Advance a hosted customer's model list without reselecting their key.

OMN-18265: a retryable provider failure may be reissued only on the customer's
own key; a house credential is never a lawful successor. OMN-21217 walks that
key's captured model order before its bounded same-model retries. Neither step
reselects the credential or consults the platform ladder.

OMN-25827: only a customer's route is retried this way. A house overlay route
(``cost_tier`` ``house_overlay``) has no customer key to protect and returns ``None``
here, so its failure reaches the escalation decision.

OMN-28736: a model the provider does not offer to this key is passed by, not the
end of the task. Once the list is used up, a model whose failure was temporary is
asked again, first choice first, within the same retry limit.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.container.container_customer_model_list import (
    CUSTOMER_MODEL_LIST,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.routing.tenant_overlay_resolver import HOUSE_OVERLAY_COST_TIER


class _CustomerRetryWorkflow(Protocol):
    """What the retry reads and advances on the orchestrator's workflow state.

    Declared here rather than imported, because the orchestrator's workflow
    module imports this one: importing its state back makes a module cycle.
    """

    customer_route_retry_count: int
    customer_route_retry_backend_ref: str | None

    @property
    def current_tier_name(self) -> str | None: ...

    @property
    def request(self) -> ModelDelegationRequest | None: ...

    @property
    def routing_decision(self) -> ModelRoutingDecision | None: ...


def next_customer_retry(
    workflow: _CustomerRetryWorkflow,
    *,
    max_retries_for: Callable[[str], int | None],
    is_blocked: Callable[[str], bool],
    provider_said_do_not_retry: bool = False,
    failures: Mapping[str, EnumChosenModelFailure] | None = None,
    key_refused: bool = False,
) -> ModelRoutingDecision | ModelRoutingIntent | None:
    """Walk chosen models first; then ask the busy ones again, bounded.

    ``failures`` holds why each model last gave no answer; only a temporary
    failure is asked again (OMN-28736). A refused key is refused for every
    model, so ``key_refused`` never moves on to another one.

    An old decision with no candidates retains its original routing-intent
    behavior. A new decision always reuses its captured route/key, including
    a same-model reissue: a catalogue refresh must not restart or widen it.
    """
    # OMN-26620 Amendment 23, item 5: ``x-should-retry: false`` (Anthropic,
    # Reflection) means asking the same backend again cannot help. About a model
    # that is not offered to this key it says nothing of the next one.
    decision = workflow.routing_decision
    failures = failures or {}
    if (
        workflow.current_tier_name != TENANT_OVERLAY_TIER_NAME
        or workflow.request is None
        or decision is None
        or (
            provider_said_do_not_retry
            and failures.get(decision.selected_model)
            is not EnumChosenModelFailure.NOT_OFFERED
        )
    ):
        return None
    # OMN-25827: the house tenant's own overlay row is one rung of the platform
    # chain (local, then OpenRouter, then Claude API), not a customer's chosen
    # provider. Re-asking the backend that just refused it pins the run to one
    # model; the escalation decision climbs to the next rung instead.
    if decision.cost_tier == HOUSE_OVERLAY_COST_TIER:
        return None
    backend_ref = (decision.selected_backend_ref or "").strip()
    max_retries = max_retries_for(backend_ref)
    if max_retries is None:
        return None
    if workflow.customer_route_retry_backend_ref != backend_ref:
        workflow.customer_route_retry_backend_ref = backend_ref
        workflow.customer_route_retry_count = 0
    step = CUSTOMER_MODEL_LIST.handle(
        tuple(decision.model_candidates or (decision.selected_model,)),
        asked=decision.selected_model,
        failures=failures,
        key_refused=key_refused,
        is_blocked=is_blocked,
        retries_used=workflow.customer_route_retry_count,
        max_retries=max_retries,
    )
    if step is None:
        return None
    model, workflow.customer_route_retry_count = step
    if decision.model_candidates:
        return decision.model_copy(update={"selected_model": model})
    return ModelRoutingIntent(payload=workflow.request)
