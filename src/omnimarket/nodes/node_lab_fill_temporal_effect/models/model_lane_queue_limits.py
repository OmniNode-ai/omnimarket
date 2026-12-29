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
    #: The fill-tick's warning time in seconds: fewer stored lines than it places in this long prints QUEUE-LOW. With
    #: none held, the pass prints none.
    queue_low_seconds: int | None = Field(default=None, ge=1)
    #: Places of each run for the oldest free lines not marked P0, ahead of the P0 ones. With none held, none.
    ordinary_places: int | None = Field(default=None, ge=0)


__all__ = ["ModelLaneQueueLimits"]
