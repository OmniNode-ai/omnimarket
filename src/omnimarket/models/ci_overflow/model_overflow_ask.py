# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowAsk of the CI overflow decision."""

from __future__ import annotations

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelOverflowAsk(BaseModel):
    """One waiting job's question. The two commits are 40 hex characters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_id: UUID
    repository: str
    job_key: str
    pull_request: int
    workflow_run_id: int
    workflow_run_attempt: int
    asked_at: AwareDatetime
    is_pull_request: bool
    is_same_repository: bool
    is_draft: bool
    ref: str
    head_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    tested_commit: str = Field(pattern=r"^[0-9a-f]{40}$")


__all__ = ["ModelOverflowAsk"]
