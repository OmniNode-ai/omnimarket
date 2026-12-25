# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's idle-runner-waiting-job condition (OMN-28201)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumIdleRunnerOutcome(StrEnum):
    """OK: no job waits past the bound beside an idle runner of another label. ALARM: one does. INDETERMINATE: unread."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelQueuedJob(BaseModel):
    """One job GitHub holds as queued."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    job_id: int
    name: str
    labels: tuple[str, ...]
    created_at: AwareDatetime


class ModelQueuedJobsReading(BaseModel):
    """One repository's queued jobs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[ModelQueuedJob, ...]
    #: True when a run old enough to hold a job past the bound was not read.
    truncated: bool


class ModelIdleRunnerCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelIdleRunnerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumIdleRunnerOutcome
    alarms: tuple[str, ...]
    #: Per label: idle and busy runners, waiting jobs and the oldest wait.
    readings: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which label pairs breached on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumIdleRunnerOutcome",
    "ModelIdleRunnerCommand",
    "ModelIdleRunnerResult",
    "ModelQueuedJob",
    "ModelQueuedJobsReading",
]
