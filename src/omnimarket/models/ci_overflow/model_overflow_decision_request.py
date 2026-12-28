# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowDecisionRequest of the CI overflow decision."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_ask import ModelOverflowAsk
from omnimarket.models.ci_overflow.model_overflow_backlog import ModelOverflowBacklog
from omnimarket.models.ci_overflow.model_overflow_limits import ModelOverflowLimits
from omnimarket.models.ci_overflow.model_overflow_load import ModelOverflowLoad


class ModelOverflowDecisionRequest(BaseModel):
    """Everything one decision is made from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask: ModelOverflowAsk
    backlog: ModelOverflowBacklog
    load: ModelOverflowLoad
    runs_today: int
    limits: ModelOverflowLimits
    now: AwareDatetime


__all__ = ["ModelOverflowDecisionRequest"]
