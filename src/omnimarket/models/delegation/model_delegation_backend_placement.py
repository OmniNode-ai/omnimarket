# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tier-ladder placement of a lane-added delegation backend (OMN-19215).

A lane overlay may ADD a backend, but routing only offers a backend that
``routing_tiers.yaml`` names in a tier's ``models``. A ``placement`` on the
backend's entry in the rendered bifrost contract names the tier and the rungs
the added backend is a fallback for; the routing authority appends one mirrored
tier entry per rung AFTER the tier's existing models when it loads the ladder.

``mode`` says how the mirrored entry shares work with its rung. ``fallback``
(the default) reaches the added backend when the rung is unroutable or already
tried, or when the rung has runs in flight and the added backend reads idle. ``spread`` also shares first-choice traffic with the rung: each
request picks one member of the group by a stable hash of its correlation id,
so a second host serving the same model takes about half the load (OMN-19215
AC4, RULING ledger:4257). Either way a transport failure on the member picked
first still retries the other member of the group.

These models live outside the wire package on purpose. A placement is routing
configuration read once at load, never a payload a consumer decodes, and the
bifrost config loader lifts it off the backend entry before the wire model
validates the rest, so ``ModelDelegationBackendConfig`` keeps the shape every
released consumer already accepts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.enums.enum_backend_placement_mode import EnumBackendPlacementMode


class ModelDelegationBackendPlacement(BaseModel):
    """Where an added backend sits in the routing tier ladder."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    tier: str = Field(
        ..., min_length=1, description="Name of the routing tier to join."
    )
    fallback_for: tuple[str, ...] = Field(
        default=(),
        description=(
            "backend_refs of rungs already in that tier. Each yields one "
            "mirrored entry carrying the rung's use_for. Empty (OMN-20376) "
            "declares the backend as a rung of its own: the tier file names no "
            "vendor backend and ``use_for`` below is the whole class list."
        ),
    )
    max_context_tokens: int = Field(
        ...,
        ge=1,
        description=(
            "Largest prompt this backend is offered. A mirrored entry takes the "
            "smaller of this and the rung's own max_context_tokens."
        ),
    )
    mode: EnumBackendPlacementMode = Field(
        default=EnumBackendPlacementMode.FALLBACK,
        description=(
            "fallback: offered when the rung is unroutable or already tried, "
            "or takes a first choice while the rung has runs in flight and it "
            "reads idle. spread: shares first-choice traffic with the rung, one "
            "member per request chosen by a stable hash of the correlation id."
        ),
    )
    use_for: tuple[str, ...] | None = Field(
        default=None,
        min_length=1,
        description=(
            "Task classes this backend is offered for, narrowing each rung it "
            "mirrors: the mirrored entry carries the rung's use_for restricted "
            "to these. None keeps the rung's whole use_for. A backend measured "
            "good at some of a rung's classes and not others names the good ones. "
            "A placement with no ``fallback_for`` has no rung to narrow, so it "
            "must name every class it serves here."
        ),
    )
    fast_path_threshold_tokens: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Prompt size at or under which this backend is the fast-path pick. "
            "Used only by a placement with no ``fallback_for``; a mirrored entry "
            "takes its rung's threshold."
        ),
    )
    weight: float = Field(
        default=1.0,
        gt=0,
        description=(
            "Share of first-choice traffic in spread mode, relative to the rung's "
            "own share of 1.0: a peer with weight 2.0 takes twice the requests the "
            "rung does. Set from measured capacity (concurrent slots, latency), "
            "not from preference. Ignored in fallback mode."
        ),
    )

    @model_validator(mode="after")
    def _standalone_names_its_classes(self) -> ModelDelegationBackendPlacement:
        if not self.fallback_for and self.use_for is None:
            raise ValueError(
                "a placement with no fallback_for is a rung of its own and must "
                "name the task classes it serves in use_for"
            )
        return self


class ModelPlacedDelegationBackend(BaseModel):
    """A bifrost backend that declares a placement, as the loader lifted it."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    backend_id: str = Field(..., min_length=1)
    model_name: str = Field(
        default="",
        description=(
            "The backend's served model id; a mirrored entry carries it. Empty "
            "is refused when the placement is applied, naming the backend."
        ),
    )
    placement: ModelDelegationBackendPlacement


#: Row fields a backend entry carries that the wire model does not declare, so
#: the loader lifts them off before it validates (placement: OMN-19215;
#: reasoning_effort: OMN-26365, read by the resolver from the merged entry;
#: credential_refs, credential_workspace_ids and inference_protocol: OMN-27099, read by the resolver from
#: the merged entry, so the pinned consumer's config model never sees them).
LIFTED_BACKEND_ROW_FIELDS: tuple[str, ...] = (
    "placement",
    "reasoning_effort",
    "credential_refs",
    "credential_workspace_ids",
    "inference_protocol",
)


def wire_backend_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """``entry`` without the fields the wire model does not declare."""
    return {k: v for k, v in entry.items() if k not in LIFTED_BACKEND_ROW_FIELDS}


__all__: list[str] = [
    "LIFTED_BACKEND_ROW_FIELDS",
    "ModelDelegationBackendPlacement",
    "ModelPlacedDelegationBackend",
    "wire_backend_entry",
]
