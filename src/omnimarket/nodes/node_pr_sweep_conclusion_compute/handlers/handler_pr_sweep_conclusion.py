# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which changes of a merge round may be concluded as landed (OMN-28672). Pure."""

from __future__ import annotations

from datetime import datetime

from omnimarket.models.model_pr_sweep_conclusion import (
    EnumPrMergeAction,
    EnumPrNotConfirmedReason,
    ModelPrChangeConclusion,
    ModelPrChangeRef,
    ModelPrMergedRead,
    ModelPrMergeOutcome,
    ModelPrSweepConclusionRequest,
    ModelPrSweepConclusionResult,
)


def conclude(
    candidate: ModelPrChangeRef,
    outcomes: tuple[ModelPrMergeOutcome, ...],
    reads: tuple[ModelPrMergedRead, ...],
    is_preview: bool,
) -> ModelPrChangeConclusion:
    """Return the conclusion for one change."""
    if is_preview:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.PREVIEW,
        )
    matching_outcomes = tuple(
        outcome
        for outcome in outcomes
        if outcome.repo == candidate.repo and outcome.pr_number == candidate.pr_number
    )
    if len(matching_outcomes) != 1:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.UNREAD,
        )
    outcome = matching_outcomes[0]
    if outcome.action not in (
        EnumPrMergeAction.MERGED_NOW,
        EnumPrMergeAction.ENQUEUED,
        EnumPrMergeAction.ALREADY_QUEUED,
        EnumPrMergeAction.AUTO_MERGE_ARMED,
    ):
        if outcome.action == EnumPrMergeAction.PREVIEW:
            reason = EnumPrNotConfirmedReason.PREVIEW
        elif outcome.action == EnumPrMergeAction.HELD:
            reason = EnumPrNotConfirmedReason.HELD
        elif outcome.action == EnumPrMergeAction.CAPPED:
            reason = EnumPrNotConfirmedReason.CAPPED
        elif outcome.action == EnumPrMergeAction.DISARMED:
            reason = EnumPrNotConfirmedReason.DISARMED
        else:
            reason = EnumPrNotConfirmedReason.FAILED
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=reason,
        )
    if not outcome.target_branch:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.TARGET_MISSING,
        )
    if not outcome.node_id:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.UNREAD,
        )
    matching_reads = tuple(read for read in reads if read.node_id == outcome.node_id)
    if len(matching_reads) != 1:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.UNREAD,
        )
    read = matching_reads[0]
    if (
        read.repo != candidate.repo
        or read.pr_number != candidate.pr_number
        or not read.target_branch
    ):
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.UNREAD,
        )
    valid_merged_time = False
    if read.merged_at:
        try:
            valid_merged_time = (
                datetime.fromisoformat(read.merged_at).utcoffset() is not None
            )
        except ValueError:
            valid_merged_time = False
    if read.state == "MERGED" and valid_merged_time:
        if read.target_branch != outcome.target_branch:
            return ModelPrChangeConclusion(
                repo=candidate.repo,
                pr_number=candidate.pr_number,
                confirmed=False,
                reason=EnumPrNotConfirmedReason.OTHER_TARGET,
            )
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=True,
            reason=None,
        )
    if read.state == "OPEN" and read.merged_at is None:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.QUEUED,
        )
    if read.state == "CLOSED" and read.merged_at is None:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=EnumPrNotConfirmedReason.CLOSED_UNMERGED,
        )
    return ModelPrChangeConclusion(
        repo=candidate.repo,
        pr_number=candidate.pr_number,
        confirmed=False,
        reason=EnumPrNotConfirmedReason.UNREAD,
    )


class HandlerPrSweepConclusion:
    """One conclusion per candidate, in candidate order."""

    def handle(
        self, request: ModelPrSweepConclusionRequest
    ) -> ModelPrSweepConclusionResult:
        return ModelPrSweepConclusionResult(
            conclusions=tuple(
                conclude(candidate, request.outcomes, request.reads, request.is_preview)
                for candidate in request.candidates
            )
        )


__all__ = ["HandlerPrSweepConclusion", "conclude"]
