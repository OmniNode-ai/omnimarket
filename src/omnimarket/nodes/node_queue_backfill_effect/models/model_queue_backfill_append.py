# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result for the queue backfill append effect (OMN-27478)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    ModelSkipped,
)


class ModelQueueBackfillAppendRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    queue_path: str
    facts: ModelQueueBackfillRequest


class ModelQueueBackfillAppendResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    appended: int
    printed: list[str]
    skipped: list[ModelSkipped] = Field(default_factory=list)
