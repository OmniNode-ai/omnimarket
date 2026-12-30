# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowState of the CI overflow reducer."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_day import ModelOverflowDay
from omnimarket.models.ci_overflow.model_overflow_load import ModelOverflowLoad
from omnimarket.models.ci_overflow.model_overflow_record import ModelOverflowRecord


class ModelOverflowState(BaseModel):
    """The one stored row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_id: Literal["ci_overflow"]
    load: ModelOverflowLoad
    records: tuple[ModelOverflowRecord, ...]
    today: ModelOverflowDay
    asked_floor: AwareDatetime | None


__all__ = ["ModelOverflowState"]
