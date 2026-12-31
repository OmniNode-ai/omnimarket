# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared lab admission limits a placement is judged against (OMN-28225).

The values live in the settings store's record of overlay id ``node_host_capability_compute`` and nowhere else; the
node's contract names each key with its type, unit and meaning. No model here carries a number for them.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelAdmitBars(BaseModel):
    """The limits in force. Every one is required; the stored document may also carry other readers' bars.

    ``max_load_per_core`` judges a reading that lacks a CPU or an I/O pressure; a reading with both is judged by
    ``max_cpu_psi`` and ``max_io_psi``. A host keeps one lane's memory cap plus ``headroom_gb`` free.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_load_per_core: float = Field(gt=0)
    max_cpu_psi: float = Field(gt=0, le=100)
    max_io_psi: float = Field(gt=0, le=100)
    max_swap_out_kb_s: float = Field(gt=0)
    headroom_gb: float = Field(gt=0)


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


class ModelPileBars(BaseModel):
    """The two limits on a host that is piling up (OMN-22990), judged on every reading whatever its pressures read.

    Stored under overlay id ``node_lab_placement_compute``, apart from :class:`ModelAdmitBars`: another reader of
    that record refuses a name it does not know. A limit the store does not hold is not judged.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_disk_wait_tasks: int | None = Field(default=None, gt=0)
    max_load_per_core: float | None = Field(default=None, gt=0)


class ModelPileBarsOverlay(BaseModel):
    """What a reader takes from the stored document of overlay ``node_lab_placement_compute``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    pile: ModelPileBars = ModelPileBars()


class ModelPileBarsSet(ModelPileBars):
    """The pile limits as a setting is written: a name that is not one of them is refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelPileBarsDocument(BaseModel):
    """The whole document ``onex settings set`` may store for overlay ``node_lab_placement_compute``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pile: ModelPileBarsSet


__all__ = [
    "ModelAdmitBars",
    "ModelAdmitBarsDocument",
    "ModelAdmitBarsOverlay",
    "ModelAdmitBarsSet",
    "ModelPileBars",
    "ModelPileBarsDocument",
    "ModelPileBarsOverlay",
    "ModelPileBarsSet",
]
