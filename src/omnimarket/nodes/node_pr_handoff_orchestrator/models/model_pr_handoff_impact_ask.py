# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One code graph lookup the impact step sent for a handoff request (OMN-21877)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_code_graph_lookup import EnumCodeGraphQuestion


class ModelPrHandoffImpactAsk(BaseModel):
    """The key an answer is recorded under, the question and what it was asked of."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., min_length=3, description="question:digest of the inputs.")
    question: EnumCodeGraphQuestion
    inputs: tuple[str, ...] = Field(..., min_length=1)


__all__: list[str] = ["ModelPrHandoffImpactAsk"]
