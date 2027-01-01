# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pod's memory, as the pass reads it: what its stage lines say and how many placement runners fit (OMN-28003 AC12).

Each placement starts a runner that stays in the pod following its lane. The pass limits placements
to the smaller of the stored runner count and the number that fit in the remaining memory.
On an unbounded host the stored runner count still applies.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import Field

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.operating_limits import read_limits
from omnimarket.models.model_operating_limits import ModelFillPodLimits
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_lane_fill_tick import (
    HandlerLaneFillTick,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


class ModelPassMemorySettings(ModelFillPodLimits):
    """The stored runner budget and the contract's cgroup location."""

    #: Where the pod's own cgroup is mounted.
    cgroup_dir: str = Field(min_length=1)


def pass_memory_settings(
    store: ProtocolOverlayStore | None = None,
) -> ModelPassMemorySettings:
    section = cast(
        "Mapping[str, str]",
        load_packaged_contract_section("node_lane_fill_tick_effect", "pass_memory"),
    )
    limits = read_limits(section["limits_overlay"], ModelFillPodLimits, store)
    return ModelPassMemorySettings(
        **limits.model_dump(), cgroup_dir=section["cgroup_dir"]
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


def runners_that_fit(settings: ModelPassMemorySettings) -> int:
    """Bound resident runners by the stored count and the available cgroup memory."""
    cgroup = Path(settings.cgroup_dir)
    return HandlerLaneFillTick.runner_capacity(
        settings,
        limit_bytes=_number(cgroup / "memory.max"),
        used_bytes=_working_set(cgroup),
    )


def stage_writer(
    settings: ModelPassMemorySettings, clock: Callable[[], datetime]
) -> Callable[[str], None]:
    """Write one ``STAGE`` line at once, so a pass that is killed says where it died and what it held."""
    cgroup = Path(settings.cgroup_dir)
    limit = _number(cgroup / "memory.max")

    def write(text: str, /) -> None:
        held = HandlerLaneFillTick.memory_fields(
            text,
            settings,
            used_bytes=_working_set(cgroup),
            peak_bytes=_number(cgroup / "memory.peak"),
            limit_bytes=limit,
        )
        sys.stderr.write(f"STAGE {text} at={clock():%Y-%m-%dT%H:%M:%SZ}{held}\n")
        sys.stderr.flush()

    return write


__all__ = [
    "ModelPassMemorySettings",
    "pass_memory_settings",
    "runners_that_fit",
    "stage_writer",
]
