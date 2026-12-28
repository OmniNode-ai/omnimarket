# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowWorkflowLimits of the CI overflow decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelOverflowWorkflowLimits(BaseModel):
    """ModelOverflowWorkflowLimits record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sleep_seconds: int = Field(gt=0)
    question_limit_seconds: int = Field(gt=0)
    limit_minutes: int
    stop_margin_minutes: int = Field(ge=1)
    outside_limit_minutes: int


__all__ = ["ModelOverflowWorkflowLimits"]
