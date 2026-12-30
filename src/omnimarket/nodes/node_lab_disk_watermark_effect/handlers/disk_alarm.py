# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk alarm: one ledger row per disk fault of a host, once until the fault clears (OMN-28171).

A page used to be a line in the host's own journal and an exit code: on 2026-12-22 two lab hosts had paged for hours and
over a day, and no row, message or repair followed. Three faults now write a row on the route the inode alarm uses: a
volume past its page mark, a volume that at its growth over the declared span passes its mark within the declared
horizon, and a cleanup unit that is dead. A volume's row names the folder class that grew most over the span, or says
which classes could not be measured, so its reader knows where to look first.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_growth import (
    HISTORY_LIMIT,
    HistoryEntry,
    dump_history,
    load_history,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    ACTOR,
    CONTRACT,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDiskAlarmDeclaration,
    ModelSuddenDrop,
    ModelVolumeReading,
)

_GIB = 1024**3
#: The category the channel files a post under.
CATEGORY = "host-disk"
#: Filesystems a writer can fill. A snap image is squashfs, and /boot is written by the system's own updates only.
_DATA_FILESYSTEMS = frozenset({"ext4", "xfs", "btrfs"})


class DiskFault(NamedTuple):
    """One fault: the key it is remembered under until it clears, and what its row says."""

    key: str
    text: str


def load_disk_alarm() -> ModelDiskAlarmDeclaration:
    """The alarm the contract declares; a contract with none refuses, there is no default horizon or owner."""
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelDiskAlarmDeclaration(**document["disk_alarm"])


def baseline_of(
    entries: Sequence[HistoryEntry], now: datetime, min_span_minutes: int
) -> HistoryEntry | None:
    """The newest kept reading that is at least the declared span old."""
    old = [e for e in entries if now - e[0] >= timedelta(minutes=min_span_minutes)]
    return max(old, key=lambda entry: entry[0]) if old else None


def remember(
    path: Path,
    entries: Sequence[HistoryEntry],
    now: datetime,
    values: Mapping[str, int],
    min_span_minutes: int,
) -> None:
    """Keep the baseline and what is newer, thinned so that the span always fits the history's length."""
    spacing = timedelta(minutes=min_span_minutes / (HISTORY_LIMIT / 2))
    if entries and timedelta(0) <= now - entries[-1][0] < spacing:
        return
    baseline = baseline_of(entries, now, min_span_minutes)
    kept = [
        e for e in entries if e[0] <= now and (baseline is None or e[0] >= baseline[0])
    ]
    _write_atomic(path, dump_history([*kept, (now, dict(values))][-HISTORY_LIMIT:]))


def grower(
    baseline: HistoryEntry | None, classes: Mapping[str, int], unread: Iterable[str]
) -> str:
    """Which declared folder class grew most since the baseline; what could not be measured is always named."""
    missing = ", ".join(sorted(unread))
    tail = f"; not measured: {missing}" if missing else ""
    if baseline is None:
        return f"no folder sizes from a day ago yet{tail}"
    grown = {
        name: size - baseline[1][name]
        for name, size in classes.items()
        if name in baseline[1] and size > baseline[1][name]
    }
    if not grown:
        return f"no measured folder class grew{tail}"
    name = max(grown, key=lambda key: (grown[key], key))
    return f"{name} grew most, {grown[name] / _GIB:.1f} GiB{tail}"


def volume_faults(
    host_name: str,
    volumes: Sequence[ModelVolumeReading],
    baseline: HistoryEntry | None,
    now: datetime,
    horizon_hours: float,
    folder: str,
) -> list[DiskFault]:
    """A volume past its mark, else one that reaches the mark within the horizon at its growth since the baseline."""
    faults: list[DiskFault] = []
    for volume in volumes:
        free = volume.free_bytes / _GIB
        if volume.level == "page":
            faults.append(
                DiskFault(
                    f"mark:{volume.path}",
                    f"{volume.path} on {host_name} is {volume.used_percent}% used, past its {volume.page_percent}% mark, "
                    f"{free:.0f} GiB free; {folder}",
                )
            )
            continue
        if baseline is None or volume.path not in baseline[1]:
            continue
        hours = (now - baseline[0]).total_seconds() / 3600
        rate = (baseline[1][volume.path] - volume.free_bytes) / _GIB / hours
        room = (
            (volume.page_percent - volume.used_percent)
            / 100
            * volume.total_bytes
            / _GIB
        )
        if rate > 0 and room / rate <= horizon_hours:
            faults.append(
                DiskFault(
                    f"growth:{volume.path}",
                    f"{volume.path} on {host_name} passes its {volume.page_percent}% mark in {room / rate:.0f} hours: it lost "
                    f"{rate * hours:.0f} GiB in {hours:.0f} hours and has {free:.0f} GiB free; {folder}",
                )
            )
    return faults


def drop_faults(
    host_name: str,
    volumes: Sequence[ModelVolumeReading],
    history: Sequence[HistoryEntry],
    folders: Sequence[HistoryEntry],
    sizes: Mapping[str, int],
    unread: Iterable[str],
    now: datetime,
    drop: ModelSuddenDrop | None,
) -> list[DiskFault]:
    """A volume whose free space fell by the declared size from the most it had inside the declared window.

    The folder class named is the one that grew since the last scan at or before that reading.
    """
    if drop is None:
        return []
    window = timedelta(minutes=drop.window_minutes)
    missing = tuple(unread)
    faults: list[DiskFault] = []
    for volume in volumes:
        kept = [
            (at, values[volume.path])
            for at, values in history
            if volume.path in values and timedelta(0) <= now - at <= window
        ]
        if not kept:
            continue
        high_at, high = max(kept, key=lambda item: (item[1], item[0]))
        lost = (high - volume.free_bytes) / _GIB
        if lost < drop.free_gb:
            continue
        before = [entry for entry in folders if entry[0] <= high_at]
        baseline = before[-1] if before else (folders[0] if folders else None)
        folder = grower(baseline, sizes, missing)
        faults.append(
            DiskFault(
                f"drop:{volume.path}",
                f"{volume.path} on {host_name} lost {lost:.0f} GiB in {(now - high_at).total_seconds() / 60:.0f} minutes "
                f"and has {volume.free_bytes / _GIB:.0f} GiB free; since then {folder}",
            )
        )
    return faults


def undeclared_volume_faults(
    host_name: str, mounts: str, declared: Iterable[str]
) -> list[DiskFault]:
    """A mounted data volume that no setting declares: its writers have no mark, no reading and no cleanup (OMN-28174).

    ``mounts`` is the text of ``/proc/self/mounts``. A device counts once, whatever else it is bound to, and is declared when
    any of its mount points is.
    """
    known = set(declared)
    points: dict[str, list[str]] = {}
    for line in mounts.splitlines():
        device, point, kind, *_ = [*line.split(" "), "", ""]
        if device.startswith("/dev/") and kind in _DATA_FILESYSTEMS:
            points.setdefault(device, []).append(point)
    return [
        DiskFault(
            f"undeclared:{found[0]}",
            f"{found[0]} on {host_name} is a mounted volume that no setting declares, so nothing watches or cleans what is "
            "written there",
        )
        for found in (sorted(p, key=len) for p in points.values())
        if not known.intersection(found)
        and not (found[0] == "/boot" or found[0].startswith("/boot/"))
    ]


def alarm_row(
    declaration: ModelDiskAlarmDeclaration, host_name: str, fault: DiskFault, stamp: str
) -> str:
    return (
        f"{stamp} | FRICTION | lane={declaration.lane} | ticket={declaration.ticket}"
        f" | cost=est ~0.5 lane-hours; a full volume refuses every lane and build on the host; ({declaration.ticket})"
        f" | owner={declaration.owner} | host={host_name} | actor={ACTOR} | {fault.text}"
    )


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "CATEGORY",
    "DiskFault",
    "alarm_row",
    "baseline_of",
    "grower",
    "load_disk_alarm",
    "load_history",
    "remember",
    "undeclared_volume_faults",
    "volume_faults",
]
