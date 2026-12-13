# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result for the queue backfill append effect (OMN-27478)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)


class ModelQueueBackfillAppendRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    queue_path: str
    facts: ModelQueueBackfillRequest


class ModelQueueBackfillAppendResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    appended: int
    printed: list[str]
