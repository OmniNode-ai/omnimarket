# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a dispatch asks about its goal binding, and the answer (OMN-28612)."""

from __future__ import annotations

from datetime import timedelta

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.events.pr_landing.model_pr_landing_intent import ModelPrLandingIntent
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.models.pr_landing_goal.model_pr_landing_goal_binding import (
    ModelPrLandingGoalBinding,
)


class ModelPrLandingGoalBindingRequest(BaseModel):
    """One dispatch that may carry a binding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    intent: ModelPrLandingIntent = Field(..., description="The intent dispatched.")
    generation: int = Field(..., description="The number of this dispatch.")
    judged: ModelPrLandingGoalJudged | None = Field(
        ..., description="The newest goal judgment of the row."
    )
    goal_fact_max_age: timedelta | None = Field(
        ..., description="The configured freshness bound; None declares no goal rule."
    )


class ModelPrLandingGoalBindingResult(BaseModel):
    """The binding the dispatch writes; None leaves it unbound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    binding: ModelPrLandingGoalBinding | None = Field(
        default=None, description="Written into both the command and the flight."
    )


__all__: list[str] = [
    "ModelPrLandingGoalBindingRequest",
    "ModelPrLandingGoalBindingResult",
]
