# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared jobs, their own records, and the findings about them (OMN-28248)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class EnumQuietJobReason(StrEnum):
    """Why a declared job is in the report, in the order a finding lists them."""

    DID_NOT_RUN = "did-not-run"
    FAILED = "failed"
    REPORTED_NOTHING = "reported-nothing"
    ALARM_NOT_DELIVERED = "alarm-not-delivered"
    UNREADABLE_RECORD = "unreadable-record"


class ModelDeclaredJob(BaseModel):
    """One job that must report, with the limits the contract sets for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    expected_interval_seconds: int = Field(gt=0)
    grace_seconds: int = Field(default=0, ge=0)
    # Longest time the job may go without reporting anything; unset means not judged.
    max_silent_seconds: int | None = Field(default=None, gt=0)


class ModelLastAlarm(BaseModel):
    """What became of the job's last alarm."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["none", "delivered", "refused", "suppressed"]
    detail: str = ""


class ModelJobRecord(BaseModel):
    """A job's own record of its last run, last result and last alarm delivery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    last_run_at: AwareDatetime
    last_result: Literal["ok", "failed"]
    last_detail: str = ""
    # The last time the job reported something; unset means it never has.
    last_report_at: AwareDatetime | None = None
    last_alarm: ModelLastAlarm = ModelLastAlarm(status="none")


class ModelQuietJobReportDeclaration(BaseModel):
    """The contract's ``quiet_job_report`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    records_dir: str = Field(min_length=1)
    jobs: tuple[ModelDeclaredJob, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _job_ids_are_unique(self) -> ModelQuietJobReportDeclaration:
        ids = [job.job_id for job in self.jobs]
        if len(ids) != len(set(ids)):
            raise ValueError("jobs declare a job_id more than once")
        return self


class ModelQuietJobReportRequest(BaseModel):
    """Ask for the findings as of ``now``. It names no job and no path."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    now: AwareDatetime


class ModelQuietJobFinding(BaseModel):
    """One job that failed quietly, with every reason that applies."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    reasons: tuple[EnumQuietJobReason, ...] = Field(min_length=1)
    detail: str


class ModelQuietJobReportResult(BaseModel):
    """The jobs that were read and the findings, one per job at most."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    checked: tuple[str, ...]
    findings: tuple[ModelQuietJobFinding, ...] = ()
