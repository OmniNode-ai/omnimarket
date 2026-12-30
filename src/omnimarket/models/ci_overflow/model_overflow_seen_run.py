# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowSeenRun of the CI overflow reducer."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.enum_overflow_run_status import EnumOverflowRunStatus


class ModelOverflowSeenRun(BaseModel):
    """One outside run as seen. The last four are None when the source did not say."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_id: UUID
    run_id: int
    attempt: int
    status: EnumOverflowRunStatus
    minutes: int
    repository: str | None
    workflow_path: str | None
    event: str | None
    head_commit: str | None


__all__ = ["ModelOverflowSeenRun"]
