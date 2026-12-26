# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the read of the merge groups that dropped a head."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelQueueDropReadLimits(BaseModel):
    """The contract's ``read_limits`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_pages: int = Field(ge=1, description="Pages of a run list or job list read.")
    max_job_logs: int = Field(ge=1, description="Failed job logs read for one drop.")


class ModelLandingQueueDropReadRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    live: dict[str, dict[str, Any] | None] = Field(
        description="The tick's live reads, keyed repo#n, in the shape the green requeue node takes."
    )
    bases: dict[str, str] = Field(
        default_factory=dict,
        description="The base branch of each pull request, keyed like live; a drop with no base is not read.",
    )


class ModelLandingQueueDropReadResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    live: dict[str, dict[str, Any] | None] = Field(
        description="The live reads with queue_failed_test and queue_group_ahead filled for each drop that was read."
    )
    unread: dict[str, str] = Field(
        default_factory=dict,
        description="Each drop whose failed test was not read, and why; its live read is passed on unfilled.",
    )
    # The runtime's failure-terminal guard publishes a result carrying a cause on the contract's failed topic.
    terminal_failure_cause: str | None = Field(
        default=None,
        description="Why a GitHub read failed, set only when no drop was filled.",
    )
