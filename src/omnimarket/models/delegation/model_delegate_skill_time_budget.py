# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The delegate skill's time budget, as a settings record (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDelegateSkillTimeBudget(BaseModel):
    """The whole time one run has, delivery margin included."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_budget_seconds: int = Field(strict=True, ge=1, le=3600)


__all__ = ["ModelDelegateSkillTimeBudget"]
