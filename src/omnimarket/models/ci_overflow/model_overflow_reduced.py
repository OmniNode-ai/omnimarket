# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowReduced of the CI overflow reducer."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_day import ModelOverflowDay
from omnimarket.models.ci_overflow.model_overflow_load import ModelOverflowLoad
from omnimarket.models.ci_overflow.model_overflow_record import ModelOverflowRecord


class ModelOverflowReduced(BaseModel):
    """The published record; never the whole state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    cause: str
    changed: bool
    ask_id: UUID | None
    record: ModelOverflowRecord | None
    due: tuple[ModelOverflowRecord, ...]
    load: ModelOverflowLoad
    today: ModelOverflowDay


__all__ = ["ModelOverflowReduced"]
