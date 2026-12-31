# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill's operating limits, read from the settings store."""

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
    #: Ordinary lines allowed alongside P0 on independent pinned hosts. With none held, none.
    ordinary_places: int | None = Field(default=None, ge=0)


class ModelLaneQueueRoomLimits(BaseModel):
    """The complete lane_queue_room_limits record for one plan or placement pass."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    max_attempts: int = Field(ge=1)
    #: This many no-host or host-fault answers in a row, with no line placed between them, stop the run.
    max_stop_answers_in_a_row: int = Field(ge=1)
    #: A run that placed under this share of ``min(room, pending)`` is flagged in its answer.
    shortfall_percent: int = Field(ge=1, le=100)
    #: A started line with no CLAIM is left alone this long: its runner may still be placing the lane.
    settle_seconds: int = Field(ge=1)
    #: A placed line with no CLAIM after this long never started; older than ``claim_lookback_seconds`` it is not judged.
    claim_grace_seconds: int = Field(ge=1)
    claim_lookback_seconds: int = Field(ge=1)
    max_restarts: int = Field(ge=0)
    #: Starts the lab's own hosts refused (exit 75) in a row before the line is sent once a ``host_state_delay_seconds``, not once a pass.
    max_host_state_ends: int = Field(ge=1)
    host_state_delay_seconds: int = Field(ge=1)
    #: Age at which a remote claim without a terminal stops occupying a place.
    running_life_seconds: int = Field(ge=1)
    #: Read ahead for claims stamped by a host whose clock runs fast.
    clock_skew_seconds: int = Field(ge=0)
    #: Lines the tick leases per place, so refusals can give their slots back.
    lease_factor: int = Field(ge=1)


__all__ = ["ModelLaneQueueLimits", "ModelLaneQueueRoomLimits"]
