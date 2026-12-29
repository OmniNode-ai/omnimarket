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

import json
import os
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import yaml
from pydantic import ValidationError

from omnimarket.handlers.bus_binding.node_event_bus_overlay import (
    NODE_OVERLAYS_RELATIVE_PATH,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolAlarmChannel,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_growth import (
    HISTORY_LIMIT,
    HistoryEntry,
    dump_history,
    load_history,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    ACTOR,
    CONTRACT,
    STAMP_FORMAT,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDiskAlarm,
    ModelDiskAlarmDeclaration,
    ModelInstallerDataVolumes,
    ModelInstallerRamFilesystem,
    ModelSuddenDrop,
    ModelVolumeReading,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)

_GIB = 1024**3
#: The category the channel files a post under, and the state keys of a posted and of an ended fault.
CATEGORY = "host-disk"
_POSTED, _ENDED = "posted ", "ended "
#: Filesystems a writer can fill. A snap image is squashfs, and /boot is written by the system's own updates only.
_DATA_FILESYSTEMS = frozenset({"ext4", "xfs", "btrfs"})
#: The host installer's declarations under the workspace config root; the installer reads the same files.
_INSTALLER_FOLDER = NODE_OVERLAYS_RELATIVE_PATH / "node_host_installer_effect"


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


def list_volume(path: str) -> None:
    """Read one entry of a volume's folder; OSError when the volume cannot be listed."""
    with os.scandir(path) as entries:
        next(entries, None)


def installer_volumes(
    config_root: str, host_name: str, home: Path
) -> tuple[tuple[str, ...], list[DiskFault]]:
    """The mount points the host installer declares for ``host_name``, and a fault per declaration that cannot be read.

    A volume whose install never ran has no mount table line and no unit, so only the declaration names it. A blank
    ``config_root`` declares nothing: the process has none of the installer's config.
    """
    documents: tuple[
        tuple[str, type[ModelInstallerDataVolumes | ModelInstallerRamFilesystem]], ...
    ] = (
        ("data-volumes.yaml", ModelInstallerDataVolumes),
        ("ram-filesystem.yaml", ModelInstallerRamFilesystem),
    )
    points: list[str] = []
    faults: list[DiskFault] = []
    for name, model in documents if config_root else ():
        try:
            text = (Path(config_root) / _INSTALLER_FOLDER / name).read_text(
                encoding="utf-8"
            )
            document = model.model_validate(yaml.safe_load(text))
            # The installer writes the running user's home as $HOME.
            points += [
                point.replace("$HOME", str(home), 1)
                for point in document.mount_points(host_name)
            ]
        except (OSError, UnicodeError, yaml.YAMLError, ValidationError) as exc:
            faults.append(
                DiskFault(
                    f"access:installer:{name}",
                    f"the data volumes {name} declares for {host_name} cannot be read ({type(exc).__name__})",
                )
            )
    return tuple(points), faults


def access_faults(
    host_name: str,
    mounts: str,
    declared: Iterable[str],
    listing: Callable[[str], None] = list_volume,
    fstab: str = "",
    installer: Iterable[str] = (),
) -> list[DiskFault]:
    """A data volume that is read-only, cannot be listed, or is declared and not mounted (OMN-28167).

    A disk that stops answering keeps its mount and its cached free space, so the byte share reads it as healthy. The
    mount options are those of the longest mount point holding the path. A folder this user may not read is not judged.

    An unmounted volume leaves its folder on the system disk, which lists and reads as healthy, so the data entries of
    ``fstab`` and the ``installer``'s mount points are compared with the mounts. A ``noauto`` entry is not meant to be
    mounted, and no mounts reading judges nothing.
    """
    options: dict[str, set[str]] = {}
    devices: dict[str, str] = {}
    for line in mounts.splitlines():
        device, point, kind, flags, *_ = [*line.split(" "), "", "", ""]
        options[point] = set(flags.split(","))
        data = device.startswith("/dev/") and kind in _DATA_FILESYSTEMS
        if data and len(point) < len(devices.get(device, point + "/")):
            devices[device] = point
    absent: set[str] = set()
    for line in fstab.splitlines():
        cells = line.split()
        if len(cells) < 4 or cells[0].startswith("#") or not options:
            continue
        point, kind, wanted = cells[1].rstrip("/") or "/", cells[2], cells[3].split(",")
        if (
            kind in _DATA_FILESYSTEMS
            and "noauto" not in wanted
            and point not in options
        ):
            absent.add(point)
    installed = {point.rstrip("/") or "/" for point in installer}
    if options:
        absent |= installed - options.keys()
    faults: list[DiskFault] = []
    for path in sorted({*declared, *devices.values(), *installed, *absent}):
        holding = max(
            (
                point
                for point in options
                if path == point or path.startswith(point.rstrip("/") + "/")
            ),
            key=len,
            default="",
        )
        flags_held = options.get(holding, set())
        reasons = ["is not mounted"] if path in absent else []
        if path not in absent and flags_held & {"ro", "emergency_ro"}:
            reasons.append("is mounted read-only")
        try:
            listing(path)
        except PermissionError:
            pass
        except OSError as exc:
            reasons.append(f"cannot be listed ({exc.strerror or type(exc).__name__})")
        if reasons:
            faults.append(
                DiskFault(
                    f"access:{path}",
                    f"{path} on {host_name} {' and '.join(reasons)}",
                )
            )
    return faults


def alarm_row(
    declaration: ModelDiskAlarmDeclaration, host_name: str, fault: DiskFault, stamp: str
) -> str:
    return (
        f"{stamp} | FRICTION | lane={declaration.lane} | ticket={declaration.ticket}"
        f" | cost=est ~0.5 lane-hours; a full volume refuses every lane and build on the host; ({declaration.ticket})"
        f" | owner={declaration.owner} | host={host_name} | actor={ACTOR} | {fault.text}"
    )


def raise_disk_alarms(
    host_name: str,
    faults: Sequence[DiskFault],
    declaration: ModelDiskAlarmDeclaration,
    *,
    now: datetime,
    appender: ProtocolReadingAppender | None,
    state_file: Path,
    persist: bool,
    channel: ProtocolAlarmChannel | None = None,
    new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    judged: str = "",
) -> tuple[ModelDiskAlarm, ...]:
    """One alarm per fault; its row is appended once, and again only after the fault has cleared and the quiet hours have passed.

    The alert channel gets one post when a fault begins and one when it ends (OMN-28174). A row or a post that did not go out is
    not remembered, so the next tick tries again, and the alarm says why.

    ``judged`` is the key prefix ``faults`` is complete for: a remembered fault outside it is neither over nor forgotten.
    Empty means every fault of the host."""
    stamp = now.strftime(STAMP_FORMAT)
    known = _load_state(state_file)
    present = {fault.key for fault in faults}
    quiet = timedelta(hours=declaration.quiet_hours)
    # A fault that comes and goes around its limit (a volume at 84.9 and 85.1 percent) stays one row for the quiet hours.
    state = {
        key: at
        for key, at in known.items()
        if not _fault_key(key).startswith(judged)
        or key.startswith(_POSTED)
        or key in present
        or now - _parse(at, now) < quiet
    }
    if persist and channel is not None:
        for key in [k for k in state if k.startswith(_POSTED)]:
            fault_key = key.removeprefix(_POSTED)
            if fault_key in present or not fault_key.startswith(judged):
                continue
            ended = channel.send(
                category=CATEGORY,
                text=f":white_check_mark: Lab disks, {host_name}: over: {fault_key.replace(':', ' ', 1)}",
            )
            if ended.delivered:
                del state[key]
                state[_ENDED + fault_key] = stamp
    alarms: list[ModelDiskAlarm] = []
    for fault in faults:
        row = alarm_row(declaration, host_name, fault, stamp)
        written, note = False, ""
        if not persist:
            note = "dry run: row not appended"
        elif fault.key in state:
            note = f"already alarmed at {state[fault.key]}"
        elif appender is None:
            note = f"{declaration.ledger_append_command_env} is not set: the alarm row has no ledger route"
        else:
            outcome = appender.append(row + "\n", new_id())
            written = outcome.ok
            if outcome.ok:
                state[fault.key] = stamp
            else:
                note = f"append {outcome.status}: {outcome.message[:200]}"
        posted = False
        if persist and channel is not None and _POSTED + fault.key not in state:
            ended_at = state.get(_ENDED + fault.key)
            if ended_at is None or now - _parse(ended_at, now) >= timedelta(
                minutes=declaration.post_quiet_minutes
            ):
                receipt = channel.send(
                    category=CATEGORY,
                    text=f":rotating_light: Lab disks: {fault.text}. Owner: {declaration.owner}.",
                )
                posted = receipt.delivered
                if posted:
                    state[_POSTED + fault.key] = stamp
                else:
                    note = f"{note}; not posted: {receipt.failure}".lstrip("; ")
        alarms.append(
            ModelDiskAlarm(
                key=fault.key,
                text=fault.text,
                row=row,
                written=written,
                note=note,
                posted=posted,
            )
        )
    if persist and state != known:
        _write_atomic(state_file, json.dumps(state, sort_keys=True) + "\n")
    return tuple(alarms)


def _fault_key(state_key: str) -> str:
    return state_key.removeprefix(_POSTED).removeprefix(_ENDED)


def _parse(stamp: str, fallback: datetime) -> datetime:
    try:
        return datetime.strptime(stamp, STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return fallback


def _load_state(state_file: Path) -> dict[str, str]:
    try:
        document = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    return {str(key): str(value) for key, value in document.items()}


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "CATEGORY",
    "DiskFault",
    "access_faults",
    "alarm_row",
    "baseline_of",
    "grower",
    "installer_volumes",
    "list_volume",
    "load_disk_alarm",
    "load_history",
    "raise_disk_alarms",
    "remember",
    "undeclared_volume_faults",
    "volume_faults",
]
