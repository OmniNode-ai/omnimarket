# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared types of the pull request sweep conclusion (OMN-28672).

One typed line per change for what the merge step did, what the read after the
round answered, and what the sweep may therefore conclude.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumPrMergeAction(StrEnum):
    """What the merge step did with one change."""

    MERGED_NOW = "merged_now"
    ENQUEUED = "enqueued"
    ALREADY_QUEUED = "already_queued"
    AUTO_MERGE_ARMED = "auto_merge_armed"
    PREVIEW = "preview"
    HELD = "held"
    CAPPED = "capped"
    DISARMED = "disarmed"
    FAILED = "failed"
    RAISED = "raised"


class EnumPrNotConfirmedReason(StrEnum):
    """Why a change is not concluded as landed."""

    QUEUED = "queued"
    UNREAD = "unread"
    TARGET_MISSING = "target_missing"
    OTHER_TARGET = "other_target"
    CLOSED_UNMERGED = "closed_unmerged"
    PREVIEW = "preview"
    HELD = "held"
    CAPPED = "capped"
    DISARMED = "disarmed"
    FAILED = "failed"


class ModelPrChangeRef(BaseModel):
    """Identity of one change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    pr_number: int


class ModelPrMergeOutcome(BaseModel):
    """One line per candidate of the merge step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    pr_number: int
    target_branch: str | None
    action: EnumPrMergeAction
    node_id: str | None = None


class ModelPrMergedRead(BaseModel):
    """One answer of the read after the round."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str
    repo: str | None
    pr_number: int | None
    target_branch: str | None
    state: str | None
    merged_at: str | None


class ModelPrChangeConclusion(BaseModel):
    """The conclusion for one change; ``reason`` is None when confirmed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    pr_number: int
    confirmed: bool
    reason: EnumPrNotConfirmedReason | None


class ModelPrSweepTotals(BaseModel):
    """What all rounds of one invocation say about their changes, one line each."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prs_merged: int = 0
    prs_not_confirmed: tuple[ModelPrChangeRef, ...] = ()
    conclusions: tuple[ModelPrChangeConclusion, ...] = ()


class ModelPrSweepConclusionRequest(BaseModel):
    """The candidates of one round with its outcomes and reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[ModelPrChangeRef, ...]
    outcomes: tuple[ModelPrMergeOutcome, ...]
    reads: tuple[ModelPrMergedRead, ...]
    is_preview: bool
    # The totals of the earlier rounds of the same invocation.
    earlier: tuple[ModelPrChangeConclusion, ...] = ()


class ModelPrSweepConclusionResult(BaseModel):
    """One conclusion per candidate, in candidate order, and the totals with them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    conclusions: tuple[ModelPrChangeConclusion, ...]
    totals: ModelPrSweepTotals


class ModelPrNodeStatesBatchedRequest(BaseModel):
    """The whole list of node ids of one round; the reader splits it itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_ids: tuple[str, ...]


class ModelPrNodeStatesBatchedResult(BaseModel):
    """What could be read; an id with no entry is unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reads: tuple[ModelPrMergedRead, ...] = ()


__all__ = [
    "EnumPrMergeAction",
    "EnumPrNotConfirmedReason",
    "ModelPrChangeConclusion",
    "ModelPrChangeRef",
    "ModelPrMergeOutcome",
    "ModelPrMergedRead",
    "ModelPrNodeStatesBatchedRequest",
    "ModelPrNodeStatesBatchedResult",
    "ModelPrSweepConclusionRequest",
    "ModelPrSweepConclusionResult",
    "ModelPrSweepTotals",
]
