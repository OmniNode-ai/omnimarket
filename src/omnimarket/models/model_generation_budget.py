# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Field-level time-limit evidence for a single delegated code-edit loop."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Seconds = Annotated[int, Field(gt=0)]


class ModelGenerationLimit(BaseModel):
    """What was asked for, what the store declared and what the loop admitted."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    requested_seconds: Seconds | None
    declared_seconds: Seconds | None
    effective_seconds: Seconds | None
    field: str = Field(min_length=1)
    source: Literal[
        "settings_store",
        "caller",
        "packaged",
        "overlay",
        "absent",
        "invalid",
        "unreadable",
    ]
    reason: str = Field(min_length=1)
    refused: bool


class ModelGenerationBudget(BaseModel):
    """Neither execution ceilings nor the loop's elapsed time may reset on retry."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    call: ModelGenerationLimit
    loop: ModelGenerationLimit
    elapsed_ms: int = Field(ge=0)
