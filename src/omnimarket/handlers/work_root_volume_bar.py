# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane work root's volume must keep the host's free space floor free (OMN-26371, OMN-28167).

A host's lane work root holds every lane's worktree, venv and cache, so a root on a nearly full volume fails lanes
that the host's capacity bars would have admitted. The floor comes from the settings store only, per host; there is
no default floor in code. The reading is the live volume the root sits on (``statvfs`` of the root, or of its nearest
existing parent when the root is not created yet), never a recorded figure. GB means GiB (1024**3 bytes).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelVolumeReading(BaseModel):
    """One live reading of the volume a path sits on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    used_bytes: int = Field(ge=0)
    available_bytes: int = Field(ge=0)


VolumeReader = Callable[[Path], ModelVolumeReading]
VolumeAdmit = Callable[[Path], object]


class WorkRootVolumeError(Exception):
    """The work root's volume is below the free space floor, or could not be read."""


def read_live_volume(path: Path) -> ModelVolumeReading:
    """Read the volume under ``path``, walking up to the nearest existing directory."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    stat = os.statvfs(probe)
    return ModelVolumeReading(
        path=str(path),
        used_bytes=(stat.f_blocks - stat.f_bfree) * stat.f_frsize,
        available_bytes=stat.f_bavail * stat.f_frsize,
    )


def refuse_work_root_under_floor(
    root: Path,
    *,
    floor_gb: float,
    reader: VolumeReader = read_live_volume,
) -> ModelVolumeReading:
    """Return the reading when ``root``'s volume keeps ``floor_gb`` GiB free; raise otherwise."""
    try:
        reading = reader(root)
    except OSError as exc:
        raise WorkRootVolumeError(
            f"work root {root} sits on a volume that could not be read: {exc}"
        ) from exc
    if reading.available_bytes < floor_gb * 1024**3:
        free = reading.available_bytes / 1024**3
        raise WorkRootVolumeError(
            f"work root {root} sits on a volume with {free:.1f} GiB free, below the {floor_gb:g} GiB free space floor"
        )
    return reading
