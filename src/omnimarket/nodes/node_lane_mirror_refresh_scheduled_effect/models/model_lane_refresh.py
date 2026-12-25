# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the lab lane refresh schedule, its decision and the ground-state line (OMN-17541)."""

from __future__ import annotations

from datetime import datetime, time
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EnumReceiptState(StrEnum):
    """Terminal and in-flight states a refresh receipt can read in the projection."""

    GATED_OK = "GATED_OK"
    NO_MOVE = "NO_MOVE"
    BLOCKED = "BLOCKED"
    GATE_FAILED = "GATE_FAILED"
    FAILED_DIRTY = "FAILED_DIRTY"
    IN_PROGRESS = "IN_PROGRESS"


class EnumRefreshDecision(StrEnum):
    FIRE = "fire"
    WAIT_WINDOW = "wait_window"
    DONE_TODAY = "done_today"
    WAIT_BACKOFF = "wait_backoff"
    ALREADY_EMITTED = "already_emitted"
    NO_RETRY_GATE_FAILED = "no_retry_gate_failed"
    ALERT_FAILED_DIRTY = "alert_failed_dirty"
    RETRIES_EXHAUSTED = "retries_exhausted"
    RETRY_WINDOW_CLOSED = "retry_window_closed"
    NO_RETRY_REASON = "no_retry_reason"
    IN_FLIGHT = "in_flight"


class ModelRefreshSchedule(BaseModel):
    """The contract's schedule block. Read from contract.yaml only, never an env var."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_start: time
    window_end: time
    timezone: str
    min_interval_hours: int = Field(..., ge=1)
    retry_max_attempts: int = Field(..., ge=1)
    retry_base_seconds: int = Field(..., ge=1)
    retry_reasons: tuple[str, ...]
    receipts_table: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def _window_ordered(self) -> ModelRefreshSchedule:
        if self.window_start >= self.window_end:
            raise ValueError("window_local must open before it closes")
        return self


class ModelLaneReceipt(BaseModel):
    """One refresh receipt as the projection route returns it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_id: str
    identity_hash: str
    attempt: int = Field(..., ge=1)
    state: EnumReceiptState
    reason: str = ""
    ended_at: datetime | None = None


class ModelLaneRefreshCommand(BaseModel):
    """The command emitted when the window opens. It carries no identity_hash: the identity is computed inside the refresh."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_id: str
    schedule_day: str
    trigger: str
    attempt: int = Field(..., ge=1)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.lane_id, self.schedule_day, self.trigger)


class ModelLaneRefreshDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: EnumRefreshDecision
    command: ModelLaneRefreshCommand | None = None
    alert: str | None = None


class ModelLaneLine(BaseModel):
    """The one ground-state line for one lane, and the alarm conditions it fired."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_id: str
    line: str
    alarms: tuple[str, ...] = ()
