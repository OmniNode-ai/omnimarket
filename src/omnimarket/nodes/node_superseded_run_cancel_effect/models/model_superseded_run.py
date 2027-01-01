# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run the supersede rule selected (OMN-17427)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_superseded_reason import EnumSupersededReason


class ModelSupersededRun(BaseModel):
    """One run to cancel, with the fact that supersedes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    workflow_name: str
    event: str
    head_sha: str
    reason: EnumSupersededReason
    pr_number: int | None = None
    current_head_sha: str | None = None
    base_branch: str | None = None
    forced: bool = Field(
        default=False,
        description="Cancelled by force: a newer run waited past the contract's force_cancel_after_seconds.",
    )
