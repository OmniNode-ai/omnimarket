# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the GPU watch handler (OMN-18925)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ModelHostGpuWatchRequest:
    """One GPU watch observation request."""

    host: str
    state_dir: Path
    dry_run: bool = False
    probe: bool = False
    #: How many samples, one interval apart; None: until the unit is stopped.
    samples: int | None = 1


@dataclass(frozen=True, slots=True)
class ModelGpuCardSample:
    """One GPU card sample from sysfs and nvidia-smi."""

    pci: str
    present: bool
    error: str | None
    index: int | None
    name: str | None
    temp_c: float | None
    temp_mem_c: float | None
    power_w: float | None
    power_limit_w: float | None
    pstate: str | None
    fan_pct: float | None
    util_pct: float | None
    mem_used_mb: float | None
    event_reasons: str | None
    link_speed: str | None
    link_width: int | None
    link_max_speed: str | None
    link_max_width: int | None


@dataclass(frozen=True, slots=True)
class ModelGpuXidEvent:
    """One Xid event from the kernel journal."""

    boot_id: str
    monotonic_us: int
    at: str
    pci: str
    code: int
    message: str


@dataclass(frozen=True, slots=True)
class ModelHostGpuWatchResult:
    """Result of one GPU watch observation."""

    at: str
    host: str
    cards: tuple[ModelGpuCardSample, ...]
    new_xids: tuple[ModelGpuXidEvent, ...]
    alarm: str
    alarm_failure: str
    errors: tuple[str, ...]
    #: 3 when the journal was unreadable or an alarm did not get out, else 0.
    exit_code: int = 0
