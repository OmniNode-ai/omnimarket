# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Size limits of the caller list, declared in the contract (OMN-21054)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCallerListingLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_names: int = Field(..., ge=1, description="Changed names listed.")
    max_callers_per_name: int = Field(..., ge=1, description="Callers per name.")


__all__: list[str] = ["ModelCallerListingLimits"]
