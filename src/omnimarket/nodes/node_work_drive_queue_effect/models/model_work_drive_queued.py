# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one pass sent to delegation, what it left and what it hands to the orchestrator."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkDriveJobKind(BaseModel):
    """One kind of work of the planner, as the contract declares it: its task class, done test and limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind_of_work: str = Field(min_length=1)
    task_type: Literal["code_review", "code_generation"]
    done_test: str = Field(min_length=1)
    max_tokens: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)


class ModelWorkDriveSentJob(BaseModel):
    """One delegation request the pass sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    repository: str
    number: int
    head: str
    reason: str
    ticket: str
    obligation_id: str
    task_type: str
    correlation_id: UUID
    attempt: int = Field(ge=1)
    #: The backend the try pins; empty when the routing record picks.
    backend_id: str = ""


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
    sent: tuple[ModelWorkDriveSentJob, ...] = ()
    skipped: dict[str, int] = {}
    exceptions: tuple[ModelWorkDriveException, ...] = ()
    #: Why nothing could be sent, when the queue or a list it needs was unread.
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
    max_tries: int = Field(ge=1)
    refusal_limit: int = Field(gt=0)
    git_timeout_seconds: int = Field(gt=0)
