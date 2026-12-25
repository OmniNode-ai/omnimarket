# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill's operating limits, read from the settings store (overlay ``lane_queue_limits``)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneQueueLimits(BaseModel):
    """The store holds the only value; no contract, code or environment carries a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Placements a pass runs side by side, a count of lines.
    max_parallel: int = Field(ge=1)


__all__ = ["ModelLaneQueueLimits"]
