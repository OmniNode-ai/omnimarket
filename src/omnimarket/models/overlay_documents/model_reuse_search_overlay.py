# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored setting of the reuse search. No default: the value lives in the store only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelReuseSearchOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_candidates: int = Field(
        ge=1, description="K: how many ranked candidates one search keeps."
    )


__all__ = ["ModelReuseSearchOverlay"]
