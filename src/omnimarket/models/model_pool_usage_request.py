# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request for the pool usage verdict compute.

Shared by the compute and the token pool effect, which publishes it over its own rows.
"""

from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

from omnimarket.models.model_pool_label_reading import ModelPoolLabelReading
from omnimarket.models.model_pool_usage_policy import (
    ModelPoolUsagePolicy,
)


class ModelPoolUsageRequest(BaseModel):
    """Every label's measured usage, the policy to judge it by, and the clock."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    policy: ModelPoolUsagePolicy
    readings: tuple[ModelPoolLabelReading, ...]
    correlation_id: UUID

    @model_validator(mode="after")
    def _no_duplicate_labels(self) -> Self:
        seen: set[str] = set()
        for reading in self.readings:
            if reading.label in seen:
                raise ValueError(f"duplicate reading for label {reading.label}")
            seen.add(reading.label)
        return self


__all__ = ["ModelPoolLabelReading", "ModelPoolUsageRequest"]
