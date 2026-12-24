# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared jobs, their run records, and the findings about them."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumQuietJobReason(StrEnum):
    """Why a job is in the report."""

    DID_NOT_RUN = "did-not-run"
    FAILED = "failed"
    REPORTED_NOTHING = "reported-nothing"
    ALARM_NOT_DELIVERED = "alarm-not-delivered"
    UNREADABLE_RECORD = "unreadable-record"


class ModelQuietJobDeclaration(BaseModel):
    """One job that must report. Every bound is declared with the job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    expected_interval_s: int = Field(gt=0)
    quiet_after_s: int = Field(gt=0)
    record_file: str = Field(
        min_length=1,
        description="The job's record, relative to the directory of the declared list.",
    )


class ModelQuietJobList(BaseModel):
    """The declared list file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[ModelQuietJobDeclaration, ...] = Field(min_length=1)


class ModelAlarmDelivery(BaseModel):
    """What happened to the job's last alarm."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["delivered", "refused", "suppressed"]
    error: str = ""


class ModelQuietJobRecord(BaseModel):
    """A job's own last-run and last-result record. ``null`` means it never happened."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    last_run_at: AwareDatetime | None
    last_result: Literal["ok", "failed"] | None
    last_report_at: AwareDatetime | None
    last_alarm_delivery: ModelAlarmDelivery | None
    error: str = ""


class ModelQuietJobReportRequest(BaseModel):
    """One reading, at ``now``, of the jobs declared in ``jobs_file``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    now: AwareDatetime
    jobs_file: Path


class ModelQuietJobFinding(BaseModel):
    """One job that needs the operator, with every reason it does."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job: str
    reasons: tuple[EnumQuietJobReason, ...] = Field(min_length=1)
    detail: str = ""


class ModelQuietJobReportResult(BaseModel):
    """The findings, in the order of the declared list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    jobs_read: int
    findings: tuple[ModelQuietJobFinding, ...]
