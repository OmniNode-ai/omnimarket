# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One recorded code graph answer of the impact step (OMN-21877)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelPrHandoffImpactAnswer(BaseModel):
    """What the graph answered for one ask key; the first answer for a key is kept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., min_length=3)
    status: Literal["found", "not-found", "failed"]
    answered_from: str | None = Field(
        default=None, description="Commit of the stored version that answered."
    )
    paths: tuple[str, ...] = ()
    reason: str | None = Field(default=None, max_length=300)


__all__: list[str] = ["ModelPrHandoffImpactAnswer"]
