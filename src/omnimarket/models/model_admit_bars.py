# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared lab admission limits a placement is judged against (OMN-28225).

The declaration is ``settings.defaults.admit`` of the node_host_capability_compute contract, with the settings
store's document of the same node overriding any key. These models carry no number of their own.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelAdmitBars(BaseModel):
    """The limits in force: the contract defaults with the stored override laid over them.

    ``max_load_per_core`` judges a reading that lacks a CPU or an I/O pressure; a reading with both is judged by
    ``max_cpu_psi`` and ``max_io_psi``. A host keeps one lane's memory cap plus ``headroom_gb`` free.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_load_per_core: float = Field(gt=0)
    max_cpu_psi: float = Field(gt=0, le=100)
    max_io_psi: float = Field(gt=0, le=100)
    max_swap_out_kb_s: float = Field(gt=0)
    headroom_gb: float = Field(gt=0)


class ModelAdmitBarsOverride(BaseModel):
    """The keys of the stored document that placement reads; the document also carries other readers' bars."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_load_per_core: float | None = Field(default=None, gt=0)
    max_cpu_psi: float | None = Field(default=None, gt=0, le=100)
    max_io_psi: float | None = Field(default=None, gt=0, le=100)
    max_swap_out_kb_s: float | None = Field(default=None, gt=0)
    headroom_gb: float | None = Field(default=None, gt=0)


class ModelAdmitBarsOverlay(BaseModel):
    """The settings store's document of overlay ``node_host_capability_compute``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    admit: ModelAdmitBarsOverride


__all__ = ["ModelAdmitBars", "ModelAdmitBarsOverlay", "ModelAdmitBarsOverride"]
