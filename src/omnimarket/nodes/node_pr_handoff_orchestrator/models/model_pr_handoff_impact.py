# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The impact step's evidence on one handoff request's row (OMN-21877)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_answer import (
    ModelPrHandoffImpactAnswer,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_ask import (
    ModelPrHandoffImpactAsk,
)


class ModelPrHandoffImpact(BaseModel):
    """Pinned to one request and one head: asks sent on accept, answers kept as they arrive."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str = Field(
        ..., min_length=7, description="The request's head, the table's pin."
    )
    files: tuple[str, ...] = Field(..., min_length=1)
    omitted_files: int = Field(
        default=0, ge=0, description="Changed files beyond the lookup cap."
    )
    asks: tuple[ModelPrHandoffImpactAsk, ...]
    answers: tuple[ModelPrHandoffImpactAnswer, ...] = ()


__all__: list[str] = ["ModelPrHandoffImpact"]
