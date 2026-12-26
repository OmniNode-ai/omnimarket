# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed reasons a tier offered a prompt to none of its local members (OMN-23885)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from omnimarket.enums.enum_routing_exclusion import EnumRoutingExclusionReason
from omnimarket.handlers.routing.input_token_bound import (
    SERVER_UNREADABLE,
    ProtocolServedBackend,
    backend_answer_room,
    clamp_max_tokens,
    input_bound_members,
    input_skip_reason,
)
from omnimarket.models.delegation.wire import ModelTierModel
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_exclusion import (
    ModelRoutingCandidateExclusion,
)


class _Tier(Protocol):
    """The two fields of a routing tier the input bound reads."""

    @property
    def name(self) -> str: ...

    @property
    def models(self) -> Sequence[ModelTierModel]: ...


def bounded_members(
    tier: _Tier, prompt: str, backends: Mapping[str, ProtocolServedBackend]
) -> tuple[ModelTierModel, ...]:
    """The members of ``tier`` whose server can take the prompt."""
    return input_bound_members(tier.name, tier.models, prompt, backends)


def sendable_tokens(tier: _Tier, backend: ProtocolServedBackend, prompt: str) -> int:
    """The output limit of a backend that was offered ``prompt``, cut to what its window leaves.

    The routing decision carries it, so a caller that sends the decision as it is does
    not ask a small server for more than it holds.
    """
    return clamp_max_tokens(
        prompt,
        tier.name,
        backend.model_name,
        backend.max_tokens,
        endpoint_url=backend.endpoint_url,
        model_name=backend.model_name,
    )


def tier_rows(
    tier: _Tier, prompt: str, backends: Mapping[str, ProtocolServedBackend]
) -> tuple[ModelRoutingCandidateExclusion, ...]:
    """One row per member when the input bound leaves ``tier`` with none, else no row."""
    if not tier.models or bounded_members(tier, prompt, backends):
        return ()
    return tuple(
        ModelRoutingCandidateExclusion(
            tier_name=tier.name,
            backend_ref=member.backend_ref,
            model_id=member.id,
            reason=input_exclusion_reason((member,), prompt, backends),
            answer_room=(
                None
                if (backend := backends.get(member.backend_ref)) is None
                else backend_answer_room(backend, prompt)
            ),
        )
        for member in tier.models
    )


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


__all__ = [
    "bounded_members",
    "input_exclusion_reason",
    "sendable_tokens",
    "tier_rows",
]
