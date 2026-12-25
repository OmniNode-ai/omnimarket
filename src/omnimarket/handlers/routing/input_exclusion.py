# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed reason a tier offered a prompt to none of its local members (OMN-23885)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from omnimarket.enums.enum_routing_exclusion import EnumRoutingExclusionReason
from omnimarket.handlers.routing.input_token_bound import (
    SERVER_UNREADABLE,
    ProtocolServedBackend,
    input_skip_reason,
)
from omnimarket.models.delegation.wire import ModelTierModel


def input_exclusion_reason(
    models: Sequence[ModelTierModel],
    prompt: str,
    backends: Mapping[str, ProtocolServedBackend],
) -> EnumRoutingExclusionReason:
    """``TIER_SERVER_UNREADABLE`` when every member's server was unreadable, else the input bound."""
    reasons = [
        input_skip_reason(m, backends.get(m.backend_ref), prompt) for m in models
    ]
    if reasons and all(r and r.startswith(SERVER_UNREADABLE) for r in reasons):
        return EnumRoutingExclusionReason.TIER_SERVER_UNREADABLE
    return EnumRoutingExclusionReason.TIER_INPUT_BOUND_EXCEEDED


__all__ = ["input_exclusion_reason"]
