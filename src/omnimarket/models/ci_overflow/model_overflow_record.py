# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowRecord of the CI overflow reducer."""

from __future__ import annotations

from datetime import date

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.enum_overflow_phase import EnumOverflowPhase
from omnimarket.models.ci_overflow.enum_overflow_reason import EnumOverflowReason
from omnimarket.models.ci_overflow.model_overflow_ask import ModelOverflowAsk
from omnimarket.models.ci_overflow.model_overflow_backlog import ModelOverflowBacklog
from omnimarket.models.ci_overflow.model_overflow_decision import ModelOverflowDecision
from omnimarket.models.ci_overflow.model_overflow_seen_run import ModelOverflowSeenRun


class ModelOverflowRecord(BaseModel):
    """One question and what became of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask: ModelOverflowAsk
    phase: EnumOverflowPhase
    reason: EnumOverflowReason | None
    asked_from: AwareDatetime
    last_asked_at: AwareDatetime
    backlog: ModelOverflowBacklog | None
    decision: ModelOverflowDecision | None
    reserved_at: AwareDatetime | None
    reserved_on: date | None
    expires_at: AwareDatetime | None
    running_at: AwareDatetime | None
    closed_at: AwareDatetime | None
    own_run: ModelOverflowSeenRun | None


__all__ = ["ModelOverflowRecord"]
