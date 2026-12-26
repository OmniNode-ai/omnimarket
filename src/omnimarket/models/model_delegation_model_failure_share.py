# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Attempts and unanswered attempts of one model, and the stored bound that judges their share (OMN-18925)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelModelAttemptCount(BaseModel):
    """How many attempts one model made on one backend, and how many were not answered, by reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1)
    backend_id: str = Field(min_length=1)
    attempts: int = Field(ge=0)
    length_cut: int = Field(default=0, ge=0)
    http_error: int = Field(default=0, ge=0)
    time_limit: int = Field(default=0, ge=0)

    @property
    def not_answered(self) -> int:
        """Attempts that ended for one of the three counted reasons."""
        return self.length_cut + self.http_error + self.time_limit


class ModelModelFailureBound(BaseModel):
    """The share and the minimum number of attempts, both read from the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    share_percent: int = Field(ge=1, le=100)
    min_attempts: int = Field(ge=1)


__all__ = ["ModelModelAttemptCount", "ModelModelFailureBound"]
