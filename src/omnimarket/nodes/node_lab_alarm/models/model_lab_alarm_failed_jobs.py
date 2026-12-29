# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's failed-jobs condition (OMN-28033)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumFailedJobsOutcome(StrEnum):
    """OK: no Job of a watched namespace failed inside the window. ALARM: one did. INDETERMINATE: a namespace could not be read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelFailedJobsCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelFailedJobsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumFailedJobsOutcome
    alarms: tuple[str, ...]
    #: What each namespace read: its Job count and how many failed inside the window.
    readings: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which owners failed on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    #: Subjects of the namespaces read that have no failure now; the delivery ends any episode they hold.
    cleared_subjects: tuple[str, ...] = ()
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumFailedJobsOutcome",
    "ModelFailedJobsCommand",
    "ModelFailedJobsResult",
]
