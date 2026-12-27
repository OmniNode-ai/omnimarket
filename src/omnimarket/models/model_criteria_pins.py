# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""What a ticket contract was accepted against: its pinned criterion hashes (OMN-20858)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_DIGEST_PREFIX = "sha256:"


def bare_criterion_digest(value: object) -> str:
    """The bare lowercase digest of a recorded ``criterion_hash`` (OMN-26783).

    A contract may carry the digest as bare 64 hex or as ``sha256:<64hex>`` (the
    prefixed form passes core's secret scan). Every reader compares on this bare
    form, so both spellings of one digest are equal. Anything else is returned
    stripped and lowercased, unchanged in shape, so a malformed value still
    differs from every real digest.
    """
    text = str(value or "").strip().lower()
    return text.removeprefix(_DIGEST_PREFIX).strip()


class ModelCriterionPin(BaseModel):
    """One ``ac_bindings`` record: an item's binding of a label, pinned by hash."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str = Field(..., min_length=1, description="The dod_evidence item id.")
    label: str = Field(..., min_length=1, description="Canonical criterion label.")
    criterion_hash: str = Field(
        ...,
        min_length=1,
        description="sha256 of the criterion text the binding was accepted against.",
    )
    accepted: bool = Field(
        ...,
        description=(
            "True when a lane other than the binding's proposer accepted it "
            "(OMN-17427). Only an independently accepted pin re-accepts a "
            "criterion whose text moved."
        ),
    )


class ModelCriterionClaim(BaseModel):
    """One item's claim on one criterion label, through binds_ac or ac_bindings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str = Field(..., min_length=1, description="The dod_evidence item id.")
    label: str = Field(..., min_length=1, description="Canonical criterion label.")


class ModelCriterionStatement(BaseModel):
    """One ``requirements[].acceptance`` statement under a label."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(..., min_length=1, description="Canonical criterion label.")
    text: str = Field(
        ...,
        min_length=1,
        description="The statement, whitespace runs collapsed to one space.",
    )


class ModelCriteriaPins(BaseModel):
    """The criteria a ticket contract recorded, read from the contract alone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bindings: tuple[ModelCriterionPin, ...] = Field(
        default=(),
        description=(
            "Per-binding hashes, in contract order, without retired bindings "
            "and without records that carry no hash."
        ),
    )
    known_labels: tuple[str, ...] = Field(
        default=(),
        description=(
            "Every canonical label the contract claims: requirement acceptance "
            "ids, binding records and binds_ac entries."
        ),
    )
    declared_labels: tuple[str, ...] = Field(
        default=(),
        description=(
            "Labels the contract's requirements declare. The requirements block "
            "is not append-only, so a declaration is edited away, never retired."
        ),
    )
    statements: tuple[ModelCriterionStatement, ...] = Field(
        default=(),
        description="Every acceptance statement the requirements write under a label.",
    )
    claims: tuple[ModelCriterionClaim, ...] = Field(
        default=(),
        description="Every item claim on a label, before any retirement (OMN-18406).",
    )
    retired: tuple[ModelCriterionClaim, ...] = Field(
        default=(),
        description="Claims a supersedes_ac_binding entry withdrew outright.",
    )
    delivers: tuple[str, ...] = Field(
        default=(),
        description=(
            "Canonical labels the contract's own delivers field names (OMN-26963). "
            "Empty means the change delivers every live criterion of its ticket."
        ),
    )
    retired_if_absent: tuple[ModelCriterionClaim, ...] = Field(
        default=(),
        description=(
            "Independently accepted claims a no_longer_applicable entry withdraws "
            "only when the live ticket no longer carries the label."
        ),
    )


__all__ = [
    "ModelCriteriaPins",
    "ModelCriterionClaim",
    "ModelCriterionPin",
    "ModelCriterionStatement",
]
