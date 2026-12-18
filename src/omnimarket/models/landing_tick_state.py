# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass's tick state as records in the store (OMN-27691).

The landing controller script keeps the sidecar memories the next tick reads, the strict-slot record, the decisions
and outcomes logs and the tick receipt in files of one host. These models carry the same state as one request and its
result, so a pass on any host reads what the last pass wrote.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

SCOPE_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"


class EnumTickStateLog(StrEnum):
    DECISIONS = "decisions"
    OUTCOMES = "outcomes"
    RECEIPTS = "receipts"


class EnumSidecarWrite(StrEnum):
    # the tick's closing write: the sidecar is the dict given
    REPLACE = "replace"
    # a mid-tick write: the keys given over the sidecar as it is now
    MERGE = "merge"


class EnumTickStateStatus(StrEnum):
    RECORDED = "recorded"
    ALREADY_RECORDED = "already_recorded"


class ModelLandingTickStateRequest(BaseModel):
    """One tick's state to record for one scope (a repository)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str = Field(..., pattern=SCOPE_PATTERN)
    tick: int = Field(..., ge=0)
    ts: str = Field(..., min_length=1)
    mode: str = Field(..., min_length=1)
    sidecar: dict[str, Any] | None = None
    sidecar_write: EnumSidecarWrite = EnumSidecarWrite.REPLACE
    strict_slot: dict[str, Any] | None = None
    decisions: list[dict[str, Any]] = Field(default_factory=list)
    outcomes: list[dict[str, Any]] = Field(default_factory=list)
    receipt: dict[str, Any] | None = None


class ModelLandingTickStateResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    scope: str
    tick: int
    status: EnumTickStateStatus
    sidecar_records: int = 0
    strict_slot_records: int = 0
    decision_rows: int = 0
    outcome_rows: int = 0
    receipt_rows: int = 0


class ModelTickStateTopics(BaseModel):
    """The topics the tick state operation records to, as the node contract declares them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sidecar_topic: str
    strict_slot_topic: str
    log_topic: str
    receipt_topic: str
    marker_topic: str
