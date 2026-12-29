# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and answer of one write limit measurement (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWriteLimitRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    limit_bytes: int = Field(gt=0)
    paths: tuple[str, ...] = Field(min_length=1)
    interval_s: float = Field(
        gt=0, description="The least time between two measurements."
    )


class ModelWriteLimitResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    used_bytes: int = Field(
        description="The bytes counted; a lower bound once it is over the limit."
    )
    over: bool


__all__ = ["ModelWriteLimitRequest", "ModelWriteLimitResult"]
