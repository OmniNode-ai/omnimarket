# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's delegation queue-wait condition (OMN-19132)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDelegationQueueWaitOutcome(StrEnum):
    """OK: receipts were judged and none breached. ALARM: one did. NO_EVIDENCE: nothing to judge. INDETERMINATE: unreadable."""

    OK = "OK"
    ALARM = "ALARM"
    NO_EVIDENCE = "NO_EVIDENCE"
    INDETERMINATE = "INDETERMINATE"


class ModelDelegationReceiptReading(BaseModel):
    """What one recent receipt says about its queue wait and its execution time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    path: str = Field(min_length=1)
    #: None when the receipt did not measure it; never read as zero.
    queue_wait_ms: int | None = None
    execution_duration_ms: int | None = None
    #: The receipt exists but could not be read or parsed.
    unreadable: bool = False


class EnumPickupWaitReading(StrEnum):
    """What the pick-up wait reading over the window said; NO_BOUND means the settings hold no bound."""

    NO_BOUND = "NO_BOUND"
    UNDER = "UNDER"
    OVER = "OVER"
    NO_EVIDENCE = "NO_EVIDENCE"
    UNREADABLE = "UNREADABLE"


class ModelDelegationPickupRun(BaseModel):
    """One delegation run of the decisions exposure: its pick-up wait and when its row was written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: None when the terminal did not measure it; such a run is not counted.
    queue_wait_ms: int | None = None
    written_at: datetime
    #: The run's terminal outcome; None when the terminal recorded none, and such a run is not judged.
    terminal_ok: bool | None = None
    #: The typed cause of a failed run; None on a passing run or when none was recorded.
    terminal_failure_cause: str | None = None


class ModelDelegationPickupPage(BaseModel):
    """The newest page of runs; ``partial`` when it does not reach back to the window's start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs: tuple[ModelDelegationPickupRun, ...]
    partial: bool = False


class ModelDelegationQueueWaitCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without recording the run, so a probe changes nothing.
    write: bool = True


class ModelDelegationQueueWaitResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDelegationQueueWaitOutcome
    #: Recent receipts carrying both figures, so judged.
    evaluated: int = Field(ge=0)
    #: Recent receipts lacking one or both figures.
    unmeasured: int = Field(ge=0)
    #: Recent receipts that could not be read.
    unreadable: int = Field(ge=0)
    alarms: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    pickup_reading: EnumPickupWaitReading = EnumPickupWaitReading.NO_BOUND
    pickup_evidence: str = ""
    #: What the delivery did, one entry per subject.
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumDelegationQueueWaitOutcome",
    "EnumPickupWaitReading",
    "ModelDelegationPickupPage",
    "ModelDelegationPickupRun",
    "ModelDelegationQueueWaitCommand",
    "ModelDelegationQueueWaitResult",
    "ModelDelegationReceiptReading",
]
