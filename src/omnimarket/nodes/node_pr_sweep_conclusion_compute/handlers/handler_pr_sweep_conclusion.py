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
    ModelPrSweepTotals,
)


def conclude(
    candidate: ModelPrChangeRef,
    outcomes: tuple[ModelPrMergeOutcome, ...],
    reads: tuple[ModelPrMergedRead, ...],
    is_preview: bool,
) -> ModelPrChangeConclusion:
    """Return the conclusion for one change."""

    def _unconfirmed(reason: EnumPrNotConfirmedReason) -> ModelPrChangeConclusion:
        return ModelPrChangeConclusion(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            confirmed=False,
            reason=reason,
        )

    if is_preview:
        return _unconfirmed(EnumPrNotConfirmedReason.PREVIEW)

    own = [
        o
        for o in outcomes
        if o.repo == candidate.repo and o.pr_number == candidate.pr_number
    ]
    if len(own) != 1:
        return _unconfirmed(EnumPrNotConfirmedReason.UNREAD)

    outcome = own[0]
    action = outcome.action

    if action not in (
        EnumPrMergeAction.MERGED_NOW,
        EnumPrMergeAction.ENQUEUED,
        EnumPrMergeAction.ALREADY_QUEUED,
        EnumPrMergeAction.AUTO_MERGE_ARMED,
    ):
        if action == EnumPrMergeAction.PREVIEW:
            return _unconfirmed(EnumPrNotConfirmedReason.PREVIEW)
        if action == EnumPrMergeAction.HELD:
            return _unconfirmed(EnumPrNotConfirmedReason.HELD)
        if action == EnumPrMergeAction.CAPPED:
            return _unconfirmed(EnumPrNotConfirmedReason.CAPPED)
        if action == EnumPrMergeAction.DISARMED:
            return _unconfirmed(EnumPrNotConfirmedReason.DISARMED)
        return _unconfirmed(EnumPrNotConfirmedReason.FAILED)

    usable_read: ModelPrMergedRead | None = None
    if outcome.node_id:
        matching = [r for r in reads if r.node_id == outcome.node_id]
        if len(matching) == 1:
            read = matching[0]
            if (
                read.repo == candidate.repo
                and read.pr_number == candidate.pr_number
                and read.target_branch
            ):
                consistent = False
                if read.state == "MERGED":
                    if read.merged_at:
                        try:
                            parsed = datetime.fromisoformat(read.merged_at)
                        except ValueError:
                            parsed = None
                        if (
                            parsed is not None
                            and parsed.tzinfo is not None
                            and parsed.utcoffset() is not None
                        ):
                            consistent = True
                elif read.state in ("OPEN", "CLOSED"):
                    consistent = read.merged_at is None
                if consistent:
                    usable_read = read

    if usable_read is not None and usable_read.state == "OPEN":
        return _unconfirmed(EnumPrNotConfirmedReason.QUEUED)
    if usable_read is None:
        return _unconfirmed(EnumPrNotConfirmedReason.UNREAD)
    if not outcome.target_branch:
        return _unconfirmed(EnumPrNotConfirmedReason.TARGET_MISSING)
    if usable_read.target_branch != outcome.target_branch:
        return _unconfirmed(EnumPrNotConfirmedReason.OTHER_TARGET)
    if usable_read.state == "CLOSED":
        return _unconfirmed(EnumPrNotConfirmedReason.CLOSED_UNMERGED)

    return ModelPrChangeConclusion(
        repo=candidate.repo,
        pr_number=candidate.pr_number,
        confirmed=True,
        reason=None,
    )


def total(
    earlier: tuple[ModelPrChangeConclusion, ...],
    now: tuple[ModelPrChangeConclusion, ...],
) -> ModelPrSweepTotals:
    """One line per change over all rounds; a confirmation is never taken back."""
    lines = {(c.repo, c.pr_number): c for c in earlier}
    for line in now:
        key = (line.repo, line.pr_number)
        if key not in lines or not lines[key].confirmed:
            lines[key] = line
    ordered = tuple(lines[key] for key in sorted(lines))
    return ModelPrSweepTotals(
        prs_merged=sum(c.confirmed for c in ordered),
        prs_not_confirmed=tuple(
            ModelPrChangeRef(repo=c.repo, pr_number=c.pr_number)
            for c in ordered
            if not c.confirmed
        ),
        conclusions=ordered,
    )


class HandlerPrSweepConclusion:
    """One conclusion per candidate, in candidate order."""

    def handle(
        self, request: ModelPrSweepConclusionRequest
    ) -> ModelPrSweepConclusionResult:
        now = tuple(
            conclude(candidate, request.outcomes, request.reads, request.is_preview)
            for candidate in request.candidates
        )
        return ModelPrSweepConclusionResult(
            conclusions=now, totals=total(request.earlier, now)
        )


__all__ = ["HandlerPrSweepConclusion", "conclude"]
