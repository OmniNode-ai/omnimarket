# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed refusal a caller reads for a pinned backend (OMN-27892).

The error sanitizer drops a whole message that holds a sensitive word, so the
caller's line leads with its typed code, spells ``secret_ref`` as ``key_ref``
and carries no ladder report; the report goes to the log. A value in the
backend name is still redacted.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Protocol

from omnimarket.enums.enum_routing_exclusion import EnumRoutingExclusionReason
from omnimarket.handlers.routing.input_exclusion import input_exclusion_reason
from omnimarket.handlers.routing.input_token_bound import (
    ProtocolServedBackend,
    backend_answer_room,
    input_bound_members,
)
from omnimarket.handlers.routing.paid_gate import paid_gate_closed_for
from omnimarket.handlers.routing.paid_rungs import paid_rung_gate_reason
from omnimarket.inference.provider_quota_state import (
    HOST_UNREACHABLE_DISPOSITION,
    ModelProviderQuotaBlock,
    ModelProviderQuotaSnapshot,
    quota_block_for_backend,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_exclusion import (
    ModelRoutingExclusionReport,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_tier import (
    ModelRoutingTier,
)

_PIN_REFUSED_CODE = "backend_pin_refused"
_logger = logging.getLogger(__name__)


class ProtocolQuotaKeyedBackend(Protocol):
    """The parts of a declared backend that name its quota key."""

    @property
    def endpoint_url(self) -> str:
        """The URL the backend is served at."""

    @property
    def api_key_ref(self) -> str | None:
        """The reference of the key it is called with."""

    @property
    def model_name(self) -> str:
        """The model it serves."""


def quota_block_of(
    backend: ProtocolQuotaKeyedBackend,
    quota_state: ModelProviderQuotaSnapshot | None,
) -> ModelProviderQuotaBlock | None:
    """The active quota block on this backend's key, from the snapshot."""
    return quota_block_for_backend(
        quota_state,
        endpoint_url=backend.endpoint_url,
        api_key_ref=backend.api_key_ref,
        model_name=backend.model_name,
    )


def pinned_backend_refusal[BackendT: ProtocolServedBackend](
    pinned_ref: str,
    request: ModelDelegationRequest,
    report: ModelRoutingExclusionReport,
    tiers: Sequence[ModelRoutingTier],
    backend: BackendT | None,
    *,
    key_available: Callable[[BackendT], bool],
    quota_block: Callable[[BackendT], ModelProviderQuotaBlock | None],
    excluded: frozenset[str],
    floor: str | None,
) -> str:
    """Log the ladder report and return the refusal line for ``pinned_ref``.

    The ladder report walks the task class's tier order, which may never name
    the pin, so the reasons are read for the pin across every declared tier,
    with the checks the pinned branch of routing applies (no ``use_for``, no
    unreachable-host skip).
    """
    _logger.warning(
        "delegation pin refused: correlation_id=%s\n%s",
        request.correlation_id,
        report.render(),
    )
    names = [tier.name for tier in tiers]
    floor_index = names.index(floor) if floor in names else 0
    estimated_tokens = len(request.prompt) // 4
    placed = [
        (index, tier)
        for index, tier in enumerate(tiers)
        if any(m.backend_ref == pinned_ref for m in tier.models)
    ]
    found: list[EnumRoutingExclusionReason] = []
    room = None
    if pinned_ref in excluded:
        found.append(
            EnumRoutingExclusionReason.BACKEND_EXCLUDED_AFTER_TRANSPORT_FAILURE
        )
    if not placed:
        found.append(EnumRoutingExclusionReason.BACKEND_NOT_IN_ROUTING_TIERS)
    if backend is None:
        found.append(EnumRoutingExclusionReason.BACKEND_NOT_DECLARED_WITH_AN_ENDPOINT)
    else:
        if not key_available(backend):
            found.append(EnumRoutingExclusionReason.BACKEND_SECRET_REF_UNRESOLVED)
        block = quota_block(backend)
        if block is not None and block.disposition != HOST_UNREACHABLE_DISPOSITION:
            found.append(EnumRoutingExclusionReason.BACKEND_QUOTA_DOMAIN_DISABLED)
    for index, tier in placed:
        if index < floor_index:
            found.append(EnumRoutingExclusionReason.TIER_BELOW_ESCALATION_FLOOR)
            continue
        if paid_gate_closed_for(tier):
            found.append(EnumRoutingExclusionReason.TIER_PAID_GATE_CLOSED)
        elif (paid_reason := paid_rung_gate_reason(tier)) is not None:
            found.append(paid_reason)
        pinned_members = tuple(m for m in tier.models if m.backend_ref == pinned_ref)
        backends = {} if backend is None else {pinned_ref: backend}
        members = input_bound_members(
            tier.name, pinned_members, request.prompt, backends
        )
        if not members:
            found.append(
                input_exclusion_reason(pinned_members, request.prompt, backends)
            )
            if backend is not None:
                room = backend_answer_room(backend, request.prompt)
        elif all(estimated_tokens > m.max_context_tokens for m in members):
            found.append(EnumRoutingExclusionReason.PROMPT_EXCEEDS_MODEL_CONTEXT)
    exclusion = ",".join(
        reason.value.replace("secret_ref", "key_ref") for reason in dict.fromkeys(found)
    )
    return (
        f"{_PIN_REFUSED_CODE}: Caller-pinned backend_id='{pinned_ref}' is not "
        f"routable; exclusion={exclusion or 'unrecorded'}"
        + ("" if room is None else f": {room.refusal()}")
    )
