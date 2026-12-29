# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the hand-over of an accepted draft's planned steps (OMN-27838)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.landing_decision import (
    ModelLandingDraftStep,
    ModelLandingFacts,
)


class ModelDraftStepsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: tuple[ModelLandingDraftStep, ...] = Field(
        description="The planned steps no node has taken yet; empty still reaps the finished provers."
    )
    facts: ModelLandingFacts
    now: datetime
    lab_repos: tuple[str, ...]
    ledger_path: str


class ModelDraftStepsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    taken: tuple[ModelLandingDraftStep, ...] = Field(
        default=(),
        description="The planned steps a node took.",
    )
    pushes: int = Field(
        default=0, ge=0, description="The head branches the heal pushed."
    )


__all__: list[str] = ["ModelDraftStepsRequest", "ModelDraftStepsResult"]
