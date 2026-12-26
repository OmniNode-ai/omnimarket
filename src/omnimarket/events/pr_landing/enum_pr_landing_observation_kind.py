# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a landing observation reports about one PR."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingObservationKind(StrEnum):
    """The reducer accepts only these facts.

    Companion verification supplies conflicting and closed observations.
    The orchestrator evaluates OBSERVED in a separate reducer step (rows 4 to 8).
    GATE_WITHHELD reports a refusal before a write at a known head.
    """

    PUSHED = "pushed"
    READY_FOR_REVIEW = "ready_for_review"
    CONVERTED_TO_DRAFT = "converted_to_draft"
    TITLE_EDITED = "title_edited"
    HOLD_APPLIED = "hold_applied"
    HOLD_LIFTED = "hold_lifted"
    REOPENED = "reopened"
    COMPANION_OUTCOME = "companion_outcome"
    COMPANION_MERGED = "companion_merged"
    COMPANION_CONFLICTING = "companion_conflicting"
    COMPANION_CLOSED = "companion_closed"
    HEAD_CHECKS = "head_checks"
    ARMED_CONFIRMED = "armed_confirmed"
    GATE_WITHHELD = "gate_withheld"
    DISARMED = "disarmed"
    MERGED = "merged"
    CLOSED = "closed"
    BOUND_EXPIRED = "bound_expired"
    EVALUATION = "evaluation"


__all__: list[str] = ["EnumPrLandingObservationKind"]
