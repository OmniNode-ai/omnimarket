# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared lab admission limits a placement is judged against (OMN-28225).

The values live in the settings store's record of overlay id ``node_host_capability_compute`` and nowhere else; the
node's contract names each key with its type, unit and meaning. No model here carries a number for them.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelAdmitBars(BaseModel):
    """The limits in force. Each is required but the disk floors; the stored document may also carry other readers' bars.

    ``max_load_per_core`` judges a reading that lacks a CPU or an I/O pressure; a reading with both is judged by
    ``max_cpu_psi`` and ``max_io_psi``. A host keeps one lane's memory cap plus ``headroom_gb`` free.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_load_per_core: float = Field(gt=0)
    max_cpu_psi: float = Field(gt=0, le=100)
    max_io_psi: float = Field(gt=0, le=100)
    max_swap_out_kb_s: float = Field(gt=0)
    headroom_gb: float = Field(gt=0)
    #: Free space every drive of a host keeps before it is given a unit (OMN-28970): ``disk_floor_hosts`` per host,
    #: ``disk_floor_free_gb`` for a host it does not name. A record that declares neither gives no host a floor.
    disk_floor_free_gb: float | None = Field(default=None, gt=0)
    disk_floor_hosts: dict[str, float] = Field(default_factory=dict)


class ModelAdmitBarsOverlay(BaseModel):
    """What a reader takes from the stored document of overlay ``node_host_capability_compute``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    admit: ModelAdmitBars


class ModelAdmitBarsSet(ModelAdmitBars):
    """The bars as a setting is written: a name that is not one of them is refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelAdmitBarsDocument(BaseModel):
    """The whole document ``onex settings set`` may store for overlay ``node_host_capability_compute``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admit: ModelAdmitBarsSet


__all__ = [
    "ModelAdmitBars",
    "ModelAdmitBarsDocument",
    "ModelAdmitBarsOverlay",
    "ModelAdmitBarsSet",
]
