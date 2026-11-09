# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""J-cycle review-receipt models: what the landing decision reads of piece 14's review (OMN-22973).

Rebuild plan 4.1, J-cycle (piece 14 to piece 9): the landing decision consumes a signed review receipt from piece 14's
voters. The receipt is read together with the typed record of the rungs the review chain called: a rung that was
unavailable or timed out is named there with its cause, so the decision sees which rung was absent instead of a quorum
that quietly skipped it.

The signature is verified upstream (the gate-accept effect asks the verifier); this node only reads the answer.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    SHA_PATTERN,
)


class EnumReviewRungState(StrEnum):
    """What one voter call of the review chain came to, as piece 14's dispatch records it."""

    ANSWERED = "answered"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    UNPROVEN = "unproven"


#: The states that name a rung that did not give a vote. Each must carry the cause that ended its call.
ABSENT_RUNG_STATES: frozenset[EnumReviewRungState] = frozenset(
    {EnumReviewRungState.UNAVAILABLE, EnumReviewRungState.TIMEOUT}
)


class EnumReviewReceiptVerdict(StrEnum):
    PASS = "pass"
    MISSING = "missing"
    WRONG_HEAD = "wrong_head"
    UNSIGNED = "unsigned"
    BLOCKED = "blocked"
    UNTYPED_RUNG = "untyped_rung"


class ModelLandingReviewRung(BaseModel):
    """One voter call of the review chain: its rung, voter, outcome and, for an absent rung, the cause."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rung: str = Field(..., min_length=1)
    identity: str = Field(..., min_length=1)
    state: EnumReviewRungState
    cause: str = ""


class ModelLandingSignedReview(BaseModel):
    """The signed receipt piece 14 posted for a head, with the verifier's answer on its signature."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt_id: str = Field(..., min_length=1)
    head_sha: str = Field(..., pattern=SHA_PATTERN)
    signature_verified: bool
    quorum_verdict: Literal["passed", "blocked"]


class ModelLandingReviewReceiptFacts(BaseModel):
    """The review a PR needs before it lands, as the collector read it.

    ``expected_rungs`` is the review overlay's rung order. ``rungs`` is every voter call the chain made, in call order.
    ``receipt`` is None when piece 14 posted no signed receipt for the PR. Optional on the PR's facts: a PR without
    this fact decides exactly as it did before the J-cycle.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_rungs: tuple[str, ...] = Field(..., min_length=1)
    rungs: tuple[ModelLandingReviewRung, ...] = ()
    receipt: ModelLandingSignedReview | None = None


class ModelReviewReceiptReading(BaseModel):
    """The decision's reading of a head's review receipt; the absent rungs ride along whatever the verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumReviewReceiptVerdict
    detail: str
    absent_rungs: tuple[ModelLandingReviewRung, ...] = ()


__all__ = [
    "ABSENT_RUNG_STATES",
    "EnumReviewReceiptVerdict",
    "EnumReviewRungState",
    "ModelLandingReviewReceiptFacts",
    "ModelLandingReviewRung",
    "ModelLandingSignedReview",
    "ModelReviewReceiptReading",
]
