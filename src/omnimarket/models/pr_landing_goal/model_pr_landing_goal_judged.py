# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One goal-scope judgment of one open pull request (OMN-20866).

The landing watcher facts node publishes it, one per pull request it judged, and
the landing orchestrator reads it before any arm or enqueue. The producer holds
the goal rule and the ticket reads; the lander holds neither.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.enums.enum_pr_landing_goal_verdict import EnumPrLandingGoalVerdict


class ModelPrLandingGoalJudged(BaseModel):
    """Whether the goal-scope rule lets one pull request be landed, and as of when."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(..., description="The producer's pass.")
    repository: str = Field(
        ..., pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", description="owner/name."
    )
    pr_number: int = Field(..., ge=1)
    head_sha: str = Field(..., pattern=r"^[0-9a-f]{40}$", description="The head read.")
    verdict: EnumPrLandingGoalVerdict = Field(...)
    reason: str = Field(default="", description="Why it is held; empty when admitted.")
    observed_at: datetime = Field(
        ..., description="The time of the watcher state the judgment was made on."
    )

    @field_validator("observed_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            msg = "observed_at must be timezone-aware"
            raise ValueError(msg)
        return value


__all__: list[str] = ["ModelPrLandingGoalJudged"]
