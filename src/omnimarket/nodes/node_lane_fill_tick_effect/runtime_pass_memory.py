# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pod's memory, as the pass reads it: what its stage lines say and how many placement runners fit (OMN-28003 AC12).

Each placement starts a runner that stays in the pod following its lane, so a pass that places many lines holds many of
them at once, and the pod was OOMKilled at its limit (2026-12-24). The pass therefore starts no more runners than the
memory left holds. A host with no cgroup limit, or no cgroup files, is not bounded.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)

_MIB = 1024 * 1024


class ModelPassMemorySettings(BaseModel):
    """The contract's ``pass_memory``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Private memory one placement runner holds while it follows its lane.
    runner_mib: int = Field(ge=1)
    #: Memory no runner may take: the pass's own, and the floor step's process.
    reserve_mib: int = Field(ge=0)
    #: Where the pod's own cgroup is mounted.
    cgroup_dir: str = Field(min_length=1)


def pass_memory_settings() -> ModelPassMemorySettings:
    return ModelPassMemorySettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "pass_memory")
    )


def _number(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):  # absent, or "max"
        return None


def _working_set(cgroup: Path) -> int | None:
    """Memory in use less the file cache the kernel drops first, as the kubelet counts it."""
    current = _number(cgroup / "memory.current")
    if current is None:
        return None
    try:
        stat = (cgroup / "memory.stat").read_text(encoding="utf-8")
    except OSError:
        return current
    for line in stat.splitlines():
        name, _, value = line.partition(" ")
        if name == "inactive_file":
            return max(0, current - int(value))
    return current


def runners_that_fit(settings: ModelPassMemorySettings) -> int | None:
    """The placement runners the memory left holds; None when the pod has no limit to read."""
    cgroup = Path(settings.cgroup_dir)
    limit, used = _number(cgroup / "memory.max"), _working_set(cgroup)
    if limit is None or used is None:
        return None
    left = limit - used - settings.reserve_mib * _MIB
    return max(0, left // (settings.runner_mib * _MIB))


def stage_writer(
    settings: ModelPassMemorySettings, clock: Callable[[], datetime]
) -> Callable[[str], None]:
    """Write one ``STAGE`` line at once, so a pass that is killed says where it died and what it held."""
    cgroup = Path(settings.cgroup_dir)

    def write(text: str, /) -> None:
        used, peak = _working_set(cgroup), _number(cgroup / "memory.peak")
        held = "" if used is None else f" mem_mib={used // _MIB}"
        held += "" if peak is None else f" peak_mib={peak // _MIB}"
        sys.stderr.write(f"STAGE {text} at={clock():%Y-%m-%dT%H:%M:%SZ}{held}\n")
        sys.stderr.flush()

    return write


__all__ = [
    "ModelPassMemorySettings",
    "pass_memory_settings",
    "runners_that_fit",
    "stage_writer",
]
