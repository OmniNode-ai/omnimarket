# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and result of the disclaimer reading behind ``accurate``."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelAccuracyDisclaimerRequest(BaseModel):
    """An answer to read for disclaimers about itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    content: str = Field(description="The answer as the gate judges it.")
    summary: bool = Field(
        default=False,
        description="Read with the summarization list, without the bare 'unverified'.",
    )


class ModelAccuracyDisclaimer(BaseModel):
    """One occurrence of a disclaimer phrase that speaks about the answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phrase: str
    offset: int = Field(ge=0, description="Offset of the phrase in the answer.")


class ModelAccuracyDisclaimerResult(BaseModel):
    """Every disclaimer found, grouped by phrase and in the order of the answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    disclaimers: tuple[ModelAccuracyDisclaimer, ...] = ()


__all__ = [
    "ModelAccuracyDisclaimer",
    "ModelAccuracyDisclaimerRequest",
    "ModelAccuracyDisclaimerResult",
]
