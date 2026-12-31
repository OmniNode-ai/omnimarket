# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelHostDiskWritersRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    state_dir: Path
    dry_run: bool = False
    cgroup_root: Path
    proc_root: Path
    block_root: Path
    sector_bytes: int
    writers_kept: int
    commands_kept: int
    series_max_bytes: int


class ModelHostDiskWrite(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    bytes_written: int
    commands: tuple[str, ...] = ()


class ModelHostDiskWritersReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    observed_at: str
    host: str
    interval_s: float | None
    disks: tuple[ModelHostDiskWrite, ...] = ()
    cgroups: tuple[ModelHostDiskWrite, ...] = ()
    processes: tuple[ModelHostDiskWrite, ...] = ()
    errors: tuple[str, ...] = ()
