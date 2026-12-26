# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored time between two readings of a landing row (OMN-28437)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingReadingOverlay(BaseModel):
    """No key has a default: an unset value refuses with its name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reading_interval_seconds: int = Field(
        ...,
        ge=60,
        description="Seconds between two readings of one pull request, the floor of a tick schedule.",
    )


__all__: list[str] = ["ModelPrLandingReadingOverlay"]
