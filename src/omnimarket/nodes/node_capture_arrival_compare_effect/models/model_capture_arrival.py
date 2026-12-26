# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, settings and result of the capture arrival comparison (OMN-28246)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumArrivalStatus(StrEnum):
    #: Every expected host published and every gap is inside the limit.
    OK = "ok"
    #: A gap is over the limit.
    GAP = "gap"
    #: The run could not judge: unset setting, missing count or unreadable table.
    FAILED = "failed"


class ModelSourceCount(BaseModel):
    """What one host's transcripts hold for one source in the hour."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(min_length=1)
    tool_calls: int = Field(ge=0)
    prompts: int = Field(ge=0)


class ModelHostTranscriptCount(BaseModel):
    """One host's published count for one hour."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    window_start: AwareDatetime
    window_end: AwareDatetime
    sources: tuple[ModelSourceCount, ...]


class ModelArrivedCount(BaseModel):
    """Distinct events the events table holds for one host and source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    source: str
    tool_calls: int = Field(ge=0)
    prompts: int = Field(ge=0)


class ModelCaptureArrivalCompareRequest(BaseModel):
    """Compare the hour ending at window_end; unset means the last full hour."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    window_end: AwareDatetime | None = None
    published: tuple[ModelHostTranscriptCount, ...] = ()


class ModelCaptureArrivalSettings(BaseModel):
    """Settings store values. No default carries a limit or a host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_gap: int | None = Field(default=None, ge=0)
    expected_hosts: tuple[str, ...] | None = None


class ModelArrivalRow(BaseModel):
    """Sent, arrived and gap (sent minus arrived) for one host and source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    source: str
    sent_tool_calls: int
    arrived_tool_calls: int
    gap_tool_calls: int
    sent_prompts: int
    arrived_prompts: int
    gap_prompts: int


class ModelCaptureArrivalCompareResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    status: EnumArrivalStatus
    window_start: AwareDatetime
    window_end: AwareDatetime
    rows: tuple[ModelArrivalRow, ...] = ()
    failures: tuple[str, ...] = ()
    #: host/source for each gap over the limit, and each failure.
    alarms: tuple[str, ...] = ()
    #: False when the caller has no bus, so no delivery command was sent.
    alarm_published: bool = False
