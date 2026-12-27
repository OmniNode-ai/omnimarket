# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger rows one landing tick reads, and the facts derived from them.

The rows are already parsed (``ts``, ``rtype``, ``lane``, ``text``): reading the ledger files is an
effect, deriving the landing controller's ledger facts from the rows is this node's compute.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.landing_decision import (
    ModelLandingCauseOwner,
    ModelLandingCauseRelease,
)
from omnimarket.models.landing_ledger_row import (
    ModelLandingLedgerRow,
    ModelLandingLedgerRows,
)
from omnimarket.models.model_landing_binding_verdict import (
    ModelLandingBindingVerdictRow,
)
from omnimarket.models.model_landing_review import (
    ModelLandingReviewFacts,
)


class ModelLandingCauseFix(BaseModel):
    """A fix PR an open cause CLAIM declares in its fix= cell."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str
    lane: str
    cause: str


class ModelLandingCauseOwnerSkipped(BaseModel):
    """An open CLAIM whose cause owner ``ModelLandingCauseOwner`` refuses: left out of ``cause_owners`` and reported here."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    claim: str = Field(description="The CLAIM's timestamp.")
    reason: str


class ModelLandingFixerHoldUnapplied(BaseModel):
    """A fixer HOLD in force that the kill switch cannot apply, so it holds nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ts: str = Field(description="The HOLD row's timestamp.")
    reason: str


class ModelLandingLedgerFacts(BaseModel):
    """The ledger-derived facts the landing controller reads that need only the rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_read: int = Field(description="How many window rows were read.")
    fixer_hold: tuple[str, ...] = Field(
        description="Repos (or 'all') under the fixer kill switch."
    )
    fixer_hold_released_prs: tuple[str, ...] = Field(
        default=(),
        description=(
            "owner/repo#n lifted out of a fixer HOLD by a scoped RELEASE (re= plus pr=); "
            "the rest of that repository stays held."
        ),
    )
    fixer_hold_unapplied: tuple[ModelLandingFixerHoldUnapplied, ...] = Field(
        default=(),
        description="Fixer HOLDs in force that name no repository, so they hold nothing.",
    )
    cause_owners: tuple[ModelLandingCauseOwner, ...]
    cause_owners_skipped: tuple[ModelLandingCauseOwnerSkipped, ...] = Field(
        default=(),
        description="CLAIMs whose cause owner the model refuses; skipped, never raised.",
    )
    cause_releases: tuple[ModelLandingCauseRelease, ...]
    cause_fixes: tuple[ModelLandingCauseFix, ...]
    lab_passes: dict[str, tuple[str, ...]] = Field(
        description="repo#n -> every head a lab proof PASS readback recorded."
    )
    review: dict[str, ModelLandingReviewFacts] = Field(
        default_factory=dict,
        description="repo#n -> the review fact of each PR a STATUS row marks as new work or a reviewer lane gave a verdict on. A PR named by no row has no entry: the caller sends new_work false for it.",
    )
    binding_verdicts: dict[str, tuple[ModelLandingBindingVerdictRow, ...]] = Field(
        default_factory=dict,
        description="repo#n -> every accepting or refusing binding verdict a MSG or STATUS row recorded for it.",
    )
    drain_lane: str = Field(description="The live repo drain lane, or ''.")


__all__: list[str] = [
    "ModelLandingCauseFix",
    "ModelLandingCauseOwnerSkipped",
    "ModelLandingFixerHoldUnapplied",
    "ModelLandingLedgerFacts",
    "ModelLandingLedgerRow",
    "ModelLandingLedgerRows",
    "ModelLandingReviewFacts",
]
