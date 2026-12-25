# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Make a declared Claude API backend reachable by its pin, and only by its pin (OMN-27099).

The Claude API backends (the routing overlay's ``claude_api`` section) are
``explicit_pin_only`` rows appended to the routing contract. The tiers file
names none of them, so the routing authority's pinned walk had nothing to match.
This adds one tier holding the pinned backend to that walk alone: an unpinned
request never sees it, the ladder order is unchanged, and a customer tenant gets
no tier, so its pin stays refused (the backends are house scoped).
"""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.handlers.routing.customer_key_terminus import is_customer_attributed
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.models.delegation.model_claude_api_pin_tier import (
    ModelClaudeApiPinTier,
)
from omnimarket.models.delegation.wire import (
    ModelDelegationRequest,
    ModelRoutingTier,
    ModelTierModel,
)

#: The tier name a pinned Claude API decision carries. No ladder tier has it, so
#: a failed pinned call has no higher tier to escalate to.
CLAUDE_API_PIN_TIER_NAME = "claude_api_pin"


def tiers_for_pin(
    tiers: Sequence[ModelRoutingTier],
    request: ModelDelegationRequest,
) -> tuple[ModelRoutingTier, ...]:
    """``tiers``, plus the pin tier when the request pins a declared Claude API backend."""
    declared = load_delegation_routing_overlay().claude_api
    pinned_ref = request.backend_id
    backend = (
        None if declared is None or pinned_ref is None else declared.backend(pinned_ref)
    )
    if backend is None or is_customer_attributed(request.tenant_id):
        return tuple(tiers)
    model = ModelTierModel(
        id=backend.model_name,
        backend_ref=backend.backend_id,
        # The declaration states no context window; its declared token budget is
        # the only bound it gives, so a longer prompt is refused.
        max_context_tokens=backend.max_tokens,
    )
    return (
        *tiers,
        ModelClaudeApiPinTier(name=CLAUDE_API_PIN_TIER_NAME, models=(model,)),
    )


__all__ = ["CLAUDE_API_PIN_TIER_NAME", "tiers_for_pin"]
