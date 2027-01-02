# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document that says whether the lander writes goal bindings (OMN-28612)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingGoalBindingOverlay(BaseModel):
    """One boolean with no default: an absent key refuses the load."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    write_goal_binding: bool = Field(..., strict=True)


__all__: list[str] = ["ModelPrLandingGoalBindingOverlay"]
