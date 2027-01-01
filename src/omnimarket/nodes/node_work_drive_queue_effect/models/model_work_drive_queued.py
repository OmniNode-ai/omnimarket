# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one pass stored on the queue, what it left and what it hands to the orchestrator."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkDriveStoredLine(BaseModel):
    """One queue line the pass stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    repository: str
    number: int
    head: str
    reason: str
    ticket: str
    obligation_id: str


class ModelWorkDriveException(BaseModel):
    """One change no rule places: the orchestrator decides."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    number: int
    head: str | None
    reason: str
    detail: str


class ModelWorkDriveQueued(BaseModel):
    """The result of one pass over the queue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    made_at: datetime
    placing: bool
    stored: tuple[ModelWorkDriveStoredLine, ...] = ()
    skipped: dict[str, int] = {}
    exceptions: tuple[ModelWorkDriveException, ...] = ()
    #: Why nothing could be stored, when the queue or a list it needs was unread.
    unread: str = ""


class ModelWorkDriveCriteria(BaseModel):
    """The labels a change's ticket contract delivers at its head and their statements, or why they are unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    labels: tuple[str, ...] = ()
    criteria: tuple[str, ...] = ()
    unread: str = ""


class ModelWorkDriveQueueBounds(BaseModel):
    """The contract's declared bounds of the queue rules."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended_after_seconds: int = Field(gt=0)
    refusal_limit: int = Field(gt=0)
    git_timeout_seconds: int = Field(gt=0)
