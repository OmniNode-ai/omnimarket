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
    #: The fill-tick's floor and ceiling on running lanes. With none held, that pass uses its command-line value.
    min_lanes: int | None = Field(default=None, ge=0)
    max_lanes: int | None = Field(ge=0, default=None)


__all__ = ["ModelLaneQueueLimits"]
