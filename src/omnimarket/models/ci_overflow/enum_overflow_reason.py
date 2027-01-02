# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowReason of the CI overflow decision."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowReason(StrEnum):
    """Why a question is answered as it is."""

    SWITCHED_OFF = "switched_off"
    SETTINGS_UNUSABLE = "settings_unusable"
    JOB_NOT_APPROVED = "job_not_approved"
    TRIGGER_NOT_APPROVED = "trigger_not_approved"
    RUNNERS_FREE = "runners_free"
    READING_UNKNOWN = "reading_unknown"
    DAY_LIMIT = "day_limit"
    DAY_COST = "day_cost"
    SHADOW_ONLY = "shadow_only"
    NO_DECISION = "no_decision"
    MACHINES_OVERLOADED = "machines_overloaded"
    RUNS_HELD_UP = "runs_held_up"
    OVERLOADED_AND_HELD_UP = "overloaded_and_held_up"
    START_REFUSED = "start_refused"
    START_TOO_LATE = "start_too_late"
    FINISH_TOO_LATE = "finish_too_late"
    NO_RESULT = "no_result"
    NO_REPORT = "no_report"
    SUPERSEDED = "superseded"
    CALLER_GONE = "caller_gone"


__all__ = ["EnumOverflowReason"]
