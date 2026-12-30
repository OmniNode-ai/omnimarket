# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowStep of the CI overflow reducer."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_record import ModelOverflowRecord


class ModelOverflowStep(BaseModel):
    """One changed record, for the count of the day."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: ModelOverflowRecord | None
    after: ModelOverflowRecord
    micro_usd_per_minute: int


__all__ = ["ModelOverflowStep"]
