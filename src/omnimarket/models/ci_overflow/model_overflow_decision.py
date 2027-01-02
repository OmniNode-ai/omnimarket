# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowDecision of the CI overflow decision."""

from __future__ import annotations

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.enum_overflow_reason import EnumOverflowReason
from omnimarket.models.ci_overflow.enum_overflow_signal import EnumOverflowSignal
from omnimarket.models.ci_overflow.model_overflow_job import ModelOverflowJob
from omnimarket.models.ci_overflow.model_overflow_terms import ModelOverflowTerms


class ModelOverflowDecision(BaseModel):
    """ModelOverflowDecision record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_id: UUID
    goes: bool
    reason: EnumOverflowReason
    job: ModelOverflowJob | None
    overload: EnumOverflowSignal
    held_up: EnumOverflowSignal
    day_limit: int
    overtaxed_since: AwareDatetime | None
    terms: ModelOverflowTerms | None = None
    day_cost_micro_usd: int | None = None
    day_cost_limit_micro_usd: int | None = None
    # How many runs of the longest length the day's money allows; None when a run costs nothing or the answer is no.
    cost_allows_runs: int | None = None


__all__ = ["ModelOverflowDecision"]
