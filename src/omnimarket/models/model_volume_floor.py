# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The free space floor of the volume each lab host's test units write to, as the settings store holds it.

The host's system drive is never judged by it (OMN-26371, OMN-28167).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The mount of a host's system drive. The host's stored floor never judges the volume on it (OMN-28167).
SYSTEM_VOLUME = "/"
#: The settings store's record of each host's free space floor, its only home, and how a refusal names one value.
VOLUME_FLOORS_OVERLAY_ID = "lab_volume_floors"
VOLUME_FLOOR_SETTING = VOLUME_FLOORS_OVERLAY_ID + " hosts[{host}].free_floor_gb"


class ModelVolumeFloorHost(BaseModel):
    """The free space floor of one host's volume, in GiB."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    free_floor_gb: float = Field(gt=0)


class ModelVolumeFloorsOverlay(BaseModel):
    """The free space floor of every host whose volume is floored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: Annotated[tuple[ModelVolumeFloorHost, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _hosts_named_once(self) -> Self:
        names = [host.name for host in self.hosts]
        if len(names) != len(set(names)):
            raise ValueError("a host is declared once")
        return self


VolumeFloorsReader = Callable[[], ModelVolumeFloorsOverlay]


__all__ = [
    "SYSTEM_VOLUME",
    "VOLUME_FLOORS_OVERLAY_ID",
    "VOLUME_FLOOR_SETTING",
    "ModelVolumeFloorHost",
    "ModelVolumeFloorsOverlay",
    "VolumeFloorsReader",
]
