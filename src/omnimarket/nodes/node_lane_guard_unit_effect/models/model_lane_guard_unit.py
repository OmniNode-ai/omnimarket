# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and result for the lane guard unit node (OMN-22192)."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lane_closeout.model_lane_guard_end_record_settings import (
    ModelLaneGuardEndRecordSettings,
)


class EnumLaneGuardOperation(StrEnum):
    START = "start"
    LIST = "list"
    STOP = "stop"


class ModelLaneGuardUnitRequest(BaseModel):
    """One operation on a lane's guard unit ``onexlane-<lane>-<id>``.

    ``start`` needs ``command``; ``list`` and ``stop`` name the unit by ``lane`` and ``run_id``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumLaneGuardOperation
    lane: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    command: tuple[str, ...] = ()
    timeout_s: int = Field(default=600, ge=1)
    mem_max: str | None = None
    cpu_quota: int | None = None
    kind: str = "lane"
    host_name: str | None = Field(
        default=None,
        description="The lab host table row of this host; None reads the local short host name.",
    )
    end_record: ModelLaneGuardEndRecordSettings | None = Field(
        default=None,
        description="Where and how the guard writes its end record on a kill; None writes none.",
    )


class ModelLaneGuardOverlay(BaseModel):
    """The node overlay: the end-record settings the deployed guard runs with (every value an overlay's)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    end_record: ModelLaneGuardEndRecordSettings


class ModelLaneGuardCoresPerLane(BaseModel):
    """The one value a host without a declared cap needs from the lane host pool's settings record."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    cores_per_lane: int = Field(ge=1)


class ModelLaneGuardMember(BaseModel):
    """One process that carries the unit's tag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int
    age_s: int
    rss_kb: int
    cmd: str


class ModelLaneGuardUnitResult(BaseModel):
    """What one operation did. ``confirmed_empty`` is true only after a re-read of the process table
    found no process tagged with the unit; it is None for ``start`` and ``list``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumLaneGuardOperation
    unit: str
    started_pid: int | None = None
    members: tuple[ModelLaneGuardMember, ...] = ()
    killed: tuple[ModelLaneGuardMember, ...] = ()
    systemd_stopped: bool | None = None
    confirmed_empty: bool | None = None
    refusal: str | None = None
    refusal_code: Literal["host_lane_cap", "host_lane_cap_unread"] | None = None
    running_units: tuple[str, ...] = ()
    lane_cap: int | None = None
