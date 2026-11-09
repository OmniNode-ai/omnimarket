# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""J-cycle's pure reading (OMN-22973): a PR's signed review receipt on its exact head.

``read_review_receipt`` is what the landing decision asks before it merges a head that carries a review fact. Only a
receipt on the exact head, whose signature the verifier accepted and whose quorum passed, lets the head merge.

A rung that did not answer is typed, never skipped silently. The review chain calls its rungs in the overlay's order and
stops at the first rung that completes the quorum, so every expected rung before the last answered one must appear in the
record, and an unavailable or timed-out rung must carry the cause that ended its call. A record that skips an earlier rung,
or names an absent rung with no cause, is ``untyped_rung`` and holds the head. The typed absent rungs ride in the reading
whatever its verdict. No clock and no I/O.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_review_receipt import (
    ABSENT_RUNG_STATES,
    EnumReviewReceiptVerdict,
    EnumReviewRungState,
    ModelLandingReviewReceiptFacts,
    ModelReviewReceiptReading,
)

#: The named reason a held head carries, one per non-pass verdict.
SKIP_FOR_REVIEW_VERDICT: dict[EnumReviewReceiptVerdict, EnumLandingLandSkipReason] = {
    EnumReviewReceiptVerdict.MISSING: EnumLandingLandSkipReason.REVIEW_RECEIPT_MISSING,
    EnumReviewReceiptVerdict.WRONG_HEAD: EnumLandingLandSkipReason.REVIEW_RECEIPT_WRONG_HEAD,
    EnumReviewReceiptVerdict.UNSIGNED: EnumLandingLandSkipReason.REVIEW_RECEIPT_UNSIGNED,
    EnumReviewReceiptVerdict.BLOCKED: EnumLandingLandSkipReason.REVIEW_RECEIPT_BLOCKED,
    EnumReviewReceiptVerdict.UNTYPED_RUNG: EnumLandingLandSkipReason.REVIEW_RUNG_UNTYPED,
}


def _untyped_rung(fact: ModelLandingReviewReceiptFacts) -> str | None:
    """Why the rung record leaves a rung unnamed, or None when every rung up to the last answer is typed."""
    seen = {r.rung for r in fact.rungs}
    answered = [
        i
        for i, rung in enumerate(fact.expected_rungs)
        if any(
            r.rung == rung and r.state is EnumReviewRungState.ANSWERED
            for r in fact.rungs
        )
    ]
    if answered:
        skipped = [r for r in fact.expected_rungs[: max(answered)] if r not in seen]
        if skipped:
            return f"rung {', '.join(skipped)} sits before an answered rung and has no record"
    for rung in fact.rungs:
        if rung.state in ABSENT_RUNG_STATES and not rung.cause:
            return f"rung {rung.rung} voter {rung.identity} is {rung.state.value} with no cause"
    return None


def read_review_receipt(p: ModelLandingPrFacts) -> ModelReviewReceiptReading | None:
    """The reading of the PR's review receipt on its exact head, or None when the PR carries no review fact."""
    fact = p.review_receipt
    if fact is None:
        return None
    absent = tuple(r for r in fact.rungs if r.state in ABSENT_RUNG_STATES)
    receipt = fact.receipt
    if receipt is None:
        return ModelReviewReceiptReading(
            verdict=EnumReviewReceiptVerdict.MISSING,
            detail="piece 14 posted no signed review receipt for the head",
            absent_rungs=absent,
        )
    if receipt.head_sha != p.head_sha:
        return ModelReviewReceiptReading(
            verdict=EnumReviewReceiptVerdict.WRONG_HEAD,
            detail=f"receipt {receipt.receipt_id} is for {receipt.head_sha}, not the head",
            absent_rungs=absent,
        )
    if not receipt.signature_verified:
        return ModelReviewReceiptReading(
            verdict=EnumReviewReceiptVerdict.UNSIGNED,
            detail=f"the verifier did not accept the signature of receipt {receipt.receipt_id}",
            absent_rungs=absent,
        )
    untyped = _untyped_rung(fact)
    if untyped is not None:
        return ModelReviewReceiptReading(
            verdict=EnumReviewReceiptVerdict.UNTYPED_RUNG,
            detail=untyped,
            absent_rungs=absent,
        )
    if receipt.quorum_verdict != "passed":
        return ModelReviewReceiptReading(
            verdict=EnumReviewReceiptVerdict.BLOCKED,
            detail=f"receipt {receipt.receipt_id} quorum verdict is {receipt.quorum_verdict}",
            absent_rungs=absent,
        )
    named = (
        "; absent: "
        + ", ".join(
            f"{r.rung}/{r.identity} {r.state.value} ({r.cause})" for r in absent
        )
        if absent
        else ""
    )
    return ModelReviewReceiptReading(
        verdict=EnumReviewReceiptVerdict.PASS,
        detail=f"receipt {receipt.receipt_id} signed and passed on the head{named}",
        absent_rungs=absent,
    )


__all__ = ["SKIP_FOR_REVIEW_VERDICT", "read_review_receipt"]
