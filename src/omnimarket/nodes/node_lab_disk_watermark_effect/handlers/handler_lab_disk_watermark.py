# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read each declared volume against its marks, write the reading file, report the worst level."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from omnimarket.handlers.cleanup_unit_liveness import (
    check_cleanup_units,
    last_runs,
    status_line,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.bus_opener import workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_snapshot_overlay,
)
from omnimarket.models.model_host_disk_reading import (
    FILESYSTEM_CLASSES,
    FailureReason,
    ModelHostDiskRead,
    ModelHostDiskReadFailed,
    ModelHostDiskVolume,
)
from omnimarket.models.model_volume_floor import (
    SYSTEM_VOLUME,
    VOLUME_FLOOR_SETTING,
    VOLUME_FLOORS_OVERLAY_ID,
    ModelVolumeFloorsOverlay,
    VolumeFloorsReader,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolAlarmChannel,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.adapter_host_disk_bus import (
    LaneBusHostDiskPublisher,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    DiskFault,
    baseline_of,
    drop_faults,
    grower,
    load_disk_alarm,
    raise_disk_alarms,
    remember,
    undeclared_volume_faults,
    volume_faults,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_day import (
    day_file,
    load_rules,
    note_day,
    read_host_days,
    run_day_verdict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
    volume_for,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_growth import (
    HISTORY_LIMIT,
    dump_history,
    load_history,
    volume_growth,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    LaneCap,
    LaneCapStoreError,
    ProtocolHostDiskPublisher,
    ProtocolLaneCapStore,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    STAMP_FORMAT,
    InodeUsage,
    build_appender,
    inode_usage,
    load_inode_alarm,
    raise_alarms,
    read_inodes,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    Level,
    ModelClassScanSkip,
    ModelDeadCleanupUnit,
    ModelDiskAlarm,
    ModelDiskAlarmDeclaration,
    ModelHostDiskReadingSettings,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkOverlay,
    ModelLabDiskWatermarkRequest,
    ModelLabDiskWatermarkSchedule,
    ModelVolumeFloor,
    ModelVolumeFloorOverride,
    ModelVolumeGrowth,
    ModelVolumeReading,
    ModelWatermarkGrowth,
    ModelWatermarkHost,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)

NODE_NAME = "node_lab_disk_watermark_effect"
_GIB = 1024**3
OVERLAY_ENV = "ONEX_LAB_DISK_WATERMARK_OVERLAY"
CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"
LEVEL_ORDER: tuple[Level, ...] = ("ok", "warn", "page")


class WatermarkRefusalError(ValueError):
    """The overlay lacks the host, or is unreadable."""


def read_volume_floors() -> ModelVolumeFloorsOverlay:
    """The free space floors, from the settings store only: the declared store, else its snapshot topic."""
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
        live_store_document,
    )

    store = declared_store_from_inputs(VOLUME_FLOORS_OVERLAY_ID)
    return load_store_setting(
        VOLUME_FLOORS_OVERLAY_ID,
        ModelVolumeFloorsOverlay,
        explicit=live_store_document(VOLUME_FLOORS_OVERLAY_ID)
        if store is None
        else None,
        store=store,
    )


def drill_floors(host_name: str, floor_mib: int) -> VolumeFloorsReader:
    """The floor of the drill's own few-MiB volume, from the contract and never the host's stored one."""
    floors = ModelVolumeFloorsOverlay.model_validate(
        {"hosts": [{"name": host_name, "free_floor_gb": floor_mib / 1024}]}
    )
    return lambda: floors


class Usage(NamedTuple):
    total: int
    used: int
    free: int
    #: File slots (inodes) from statvfs: f_files and f_files - f_ffree. None
    #: where the filesystem reports no file-node count (f_files 0).
    total_inodes: int | None = None
    used_inodes: int | None = None


class _AlarmRoute(NamedTuple):
    declared: ModelDiskAlarmDeclaration
    appender: ProtocolReadingAppender | None
    channel: ProtocolAlarmChannel | None


#: Opens the alert channel for posts that may take this many seconds; None posts nothing.
OpenChannel = Callable[[float], ProtocolAlarmChannel | None]


def disk_usage(path: str) -> Usage:
    usage = shutil.disk_usage(path)
    stat = os.statvfs(path)
    if stat.f_files == 0:
        return Usage(usage.total, usage.used, usage.free)
    return Usage(
        usage.total,
        usage.used,
        usage.free,
        total_inodes=stat.f_files,
        used_inodes=stat.f_files - stat.f_ffree,
    )


def load_overlay(overlay_file: str = "") -> ModelLabDiskWatermarkOverlay:
    if overlay_file:
        try:
            document = yaml.safe_load(Path(overlay_file).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise WatermarkRefusalError(
                f"overlay {overlay_file} is unreadable ({type(exc).__name__})"
            ) from None
        return load_structured_overlay(
            NODE_NAME, ModelLabDiskWatermarkOverlay, explicit=document
        )
    # OMN-28081: the hosts, their volumes and the reading settings are store settings (the settings door declares
    # `hosts`, `reading` and `hosts.{name}.volumes`); this host's snapshot of the store answers before the pinned
    # bootstrap file, which holds only the values the store does not.
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    try:
        stored = read_snapshot_overlay(
            NODE_NAME,
            ModelLabDiskWatermarkOverlay,
            str(document["overlay"]["store_snapshot_root"]),
        )
    except StoreSnapshotUnusableError as exc:
        raise WatermarkRefusalError(str(exc)) from None
    if stored is not None:
        return stored
    return load_structured_overlay(
        NODE_NAME, ModelLabDiskWatermarkOverlay, file_env=OVERLAY_ENV
    )


def load_schedule() -> ModelLabDiskWatermarkSchedule:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelLabDiskWatermarkSchedule(**document["schedule"]["cadence"])


def host_row(overlay: ModelLabDiskWatermarkOverlay, name: str) -> ModelWatermarkHost:
    rows = [row for row in overlay.hosts if row.name == name]
    if len(rows) != 1:
        raise WatermarkRefusalError(
            f"{name}: {len(rows)} rows in the {NODE_NAME} overlay, so no watermark is declared for it"
        )
    return rows[0]


def level_of(free_bytes: int, floor_gb: float) -> Level:
    """``page`` when the volume has less free space than the host's floor, whatever share of it that is."""
    return "page" if free_bytes < floor_gb * _GIB else "ok"


def check_floor_above_admission(row: ModelWatermarkHost, floor_gb: float) -> None:
    """Refuse a free space floor that is not above the host's admission floor: the page must come first."""
    if floor_gb <= row.admission_floor_gb:
        raise WatermarkRefusalError(
            f"{row.name}: the free space floor of {floor_gb:g} GiB is not above the "
            f"{row.admission_floor_gb:g} GB admission floor"
        )


def _read_reading_file(
    host_name: str, environ: Mapping[str, str] | None, home: Path | None
) -> tuple[Path, dict[str, object]] | None:
    """The host's reading file and its path; None when no overlay is deployed, the host has no row or no file is written yet."""
    try:
        overlay = load_structured_overlay(
            NODE_NAME,
            ModelLabDiskWatermarkOverlay,
            environ,
            file_env=OVERLAY_ENV,
        )
    except NodeOverlayNotFoundError:
        return None
    rows = [row for row in overlay.hosts if row.name == host_name]
    if len(rows) != 1:
        return None
    target = expand(rows[0].reading_file, home if home is not None else Path.home())
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    body = json.loads(text)
    if not isinstance(body, dict):
        raise WatermarkRefusalError(f"{target} holds no JSON object")
    return target, body


def read_level(
    host_name: str, environ: Mapping[str, str] | None = None, home: Path | None = None
) -> Level | None:
    """The level in the host's reading file; None when no overlay is deployed, the host has no row or no file is written yet.

    A reading file that exists and cannot be parsed raises, so a page is never lost to a corrupt file.
    """
    found = _read_reading_file(host_name, environ, home)
    if found is None:
        return None
    target, body = found
    for known in LEVEL_ORDER:
        if body.get("level") == known:
            return known
    raise WatermarkRefusalError(f"{target} holds no level of ok, warn or page")


def _floor_file(reading_file: Path) -> Path:
    """Beside the reading file, whose shape is the contract's own model: the floor that reading was judged against."""
    return reading_file.with_name(f"{reading_file.name}.floor-gb")


def _system_floor_file(reading_file: Path) -> Path:
    """The same for the system drive, which is judged against the node's own floor."""
    return reading_file.with_name(f"{reading_file.name}.system-floor-gb")


def _stored_floor_gb(floor_file: Path) -> float | None:
    try:
        return float(floor_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def read_paged_volumes(
    host_name: str, environ: Mapping[str, str] | None = None, home: Path | None = None
) -> tuple[str, ...]:
    """One line per volume of the host's reading file that reads page: the mount, what is free, what is needed to
    get back to the free space floor, and the setting that holds the floor (OMN-28162, OMN-28167)."""
    found = _read_reading_file(host_name, environ, home)
    if found is None:
        return ()
    listed = found[1].get("volumes")
    host_floor = _stored_floor_gb(_floor_file(found[0]))
    system_floor = _stored_floor_gb(_system_floor_file(found[0]))
    lines: list[str] = []
    for item in listed if isinstance(listed, list) else []:
        volume = ModelVolumeReading.model_validate(item)
        if volume.level != "page":
            continue
        free = volume.free_bytes / _GIB
        if volume.path == SYSTEM_VOLUME:
            floor, setting = system_floor, f"{NODE_NAME} volume_floor.free_floor_gb"
        else:
            floor, setting = host_floor, VOLUME_FLOOR_SETTING.format(host=host_name)
        why = (
            f"below the {floor:g} GiB free space floor, needs {max(0.0, floor - free):.1f} GiB more free"
            if floor is not None
            else "paged by an earlier reading that holds no free space floor"
        )
        lines.append(
            f"{volume.path} has {free:.1f} GiB free, {why} (setting {setting})"
        )
    return tuple(lines)


def expand(value: str, home: Path) -> Path:
    if value.startswith("$HOME/"):
        value = str(home / value[len("$HOME/") :])
    if not value.startswith("/") or ".." in Path(value).parts or "$" in value:
        raise WatermarkRefusalError(
            f"reading_file {value!r} must begin with / or $HOME/ and hold no .."
        )
    return Path(os.path.normpath(value))


def _mounts() -> str:
    """The mounted filesystems as the kernel lists them; empty on a system without ``/proc``."""
    try:
        return Path("/proc/self/mounts").read_text(encoding="utf-8")
    except OSError:
        return ""


def _runs_file(reading_file: Path, user: bool) -> Path:
    scope = "user" if user else "system"
    return reading_file.with_name(f"{reading_file.name}.{scope}-cleanup-runs.json")


def _same_filesystem(first: str, second: str) -> bool:
    try:
        return os.stat(first).st_dev == os.stat(second).st_dev
    except OSError:
        return False


def _with_early(
    alarms: tuple[ModelDiskAlarm, ...], early: tuple[ModelDiskAlarm, ...]
) -> tuple[ModelDiskAlarm, ...]:
    """The run's alarms, each reporting the row and post that already went out for it before the scan."""
    sent = {alarm.key: alarm for alarm in early}
    merged: list[ModelDiskAlarm] = []
    for alarm in alarms:
        first = sent.get(alarm.key)
        if first is not None and (first.written or first.posted):
            update: dict[str, object] = {"posted": first.posted or alarm.posted}
            if first.written:
                update.update(written=True, row=first.row, note=first.note)
            alarm = alarm.model_copy(update=update)
        merged.append(alarm)
    return tuple(merged)


def _replace_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


class _Step(NamedTuple):
    """One lowering: when it was taken, and the cap it took the host from and to."""

    at: str
    from_cap: int
    to_cap: int


def load_volume_floor(
    override: ModelVolumeFloorOverride | None = None,
) -> ModelVolumeFloor:
    """The floor the contract declares; each field the store's override sets replaces the contract's."""
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    values: dict[str, Any] = dict(document["volume_floor"])
    if override is not None:
        for name in ModelVolumeFloor.model_fields:
            value = getattr(override, name)
            if value is not None:
                values[name] = value
    return ModelVolumeFloor(**values)


def floor_faults(
    host_name: str,
    volumes: Sequence[ModelVolumeReading],
    floor: ModelVolumeFloor,
    *,
    store: ProtocolLaneCapStore,
    now: datetime,
    state_file: Path,
    persist: bool,
) -> list[DiskFault]:
    """The floor faults of a run: one per step this episode took, and one per volume no step was taken for.

    A volume is under the floor when it is larger than the floor and its free space is below it, so a
    volume the floor could never fill is not judged. A step falls due when the last one is
    ``step_minutes`` old, and is then taken against ``store`` unless it is a dry run or the store
    refuses it; a refusal leaves the pacing alone, so the next tick tries again. When no volume is
    under the floor the episode's steps are dropped, and the pacing stays for the ``step_minutes``
    after the last step, so a volume that recovers cannot step the cap again early.
    """
    under = [
        volume
        for volume in volumes
        if volume.total_bytes > floor.free_floor_gb * _GIB
        and volume.free_bytes < floor.free_floor_gb * _GIB
    ]
    at, from_cap, to_cap, steps = _load(state_file)
    remembered = (at, from_cap, to_cap, tuple(steps))
    lowered: _Step | None = None
    blocked: str | None = None
    if under:
        last = _as_time(at)
        if last is None or now - last >= timedelta(minutes=floor.step_minutes):
            if not persist:
                blocked = "dry run"
            else:
                blocked, lowered = _lower(store, host_name, floor, now)
            if lowered is not None:
                steps.append(lowered)
                at, from_cap, to_cap = lowered
    elif persist and steps:
        steps = []
    if persist and (at, from_cap, to_cap, tuple(steps)) != remembered:
        _replace_file(state_file, _state_text(at, from_cap, to_cap, steps))
    faults: list[DiskFault] = []
    for step in steps:
        for volume in under:
            faults.append(
                DiskFault(
                    f"floor:{volume.path}:{step.at}",
                    f"{_under_text(volume, host_name, floor)}lane cap of {host_name} "
                    f"lowered from {step.from_cap} to {step.to_cap}",
                )
            )
    if not steps or blocked is not None:
        reason = (
            blocked
            if blocked is not None
            else (
                f"not lowered again before the {floor.step_minutes} minutes after the step of "
                f"{at} from {from_cap} to {to_cap} have passed"
            )
        )
        for volume in under:
            faults.append(
                DiskFault(
                    f"floor-blocked:{volume.path}",
                    f"{_under_text(volume, host_name, floor)}lane cap of {host_name} "
                    f"not lowered: {reason}",
                )
            )
    return faults


def _lower(
    store: ProtocolLaneCapStore, host_name: str, floor: ModelVolumeFloor, now: datetime
) -> tuple[str | None, _Step | None]:
    """Take one step of the host's cap down, or say why none was taken; a refusal lowers nothing."""
    try:
        cap = store.read(host_name)
    except LaneCapStoreError as error:
        return str(error), None
    if cap.cap is None:
        return "no lane cap is stored", None
    if cap.cap <= floor.cap_minimum:
        return f"already at the minimum of {floor.cap_minimum} (cap {cap.cap})", None
    new = max(floor.cap_minimum, cap.cap - floor.cap_step)
    try:
        store.set(host_name, new, cap.revision)
    except LaneCapStoreError as error:
        return str(error), None
    return None, _Step(now.strftime(STAMP_FORMAT), cap.cap, new)


def _under_text(
    volume: ModelVolumeReading, host_name: str, floor: ModelVolumeFloor
) -> str:
    """What every floor fault of a volume opens with: the volume, its host, its free space, the floor."""
    return (
        f"{volume.path} on {host_name} has {volume.free_bytes / _GIB:.0f} GiB free, "
        f"under the {floor.free_floor_gb:g} GiB floor; "
    )


def _load(state_file: Path) -> tuple[str | None, int, int, list[_Step]]:
    """The pacing and the steps a state file remembers; a missing or damaged file remembers nothing."""
    try:
        document = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, 0, 0, []
    if not isinstance(document, dict):
        return None, 0, 0, []
    at = document.get("at")
    start, end = document.get("from"), document.get("to")
    steps = _steps_of(document.get("steps"))
    if (
        not isinstance(at, str)
        or not isinstance(start, int)
        or not isinstance(end, int)
    ):
        return None, 0, 0, []
    return at, start, end, steps


def _steps_of(entries: object) -> list[_Step]:
    """The well-formed steps of a state file's ``steps``; the rest are dropped."""
    if not isinstance(entries, list):
        return []
    steps: list[_Step] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        at, start, end = entry.get("at"), entry.get("from"), entry.get("to")
        if isinstance(at, str) and isinstance(start, int) and isinstance(end, int):
            steps.append(_Step(at, start, end))
    return steps


def _as_time(stamp: str | None) -> datetime | None:
    """The step time a stamp holds, UTC; a stamp in no shape for the format holds no time."""
    if stamp is None:
        return None
    try:
        return datetime.strptime(stamp, STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _state_text(
    at: str | None, from_cap: int, to_cap: int, steps: Sequence[_Step]
) -> str:
    """The state file: the last step's time and caps for pacing, and every step of the episode."""
    return (
        json.dumps(
            {
                "at": at,
                "from": from_cap,
                "to": to_cap,
                "steps": [
                    {"at": step.at, "from": step.from_cap, "to": step.to_cap}
                    for step in steps
                ],
            },
            sort_keys=True,
        )
        + "\n"
    )


_CAP_OVERLAY = "lab_hosts"
_SETTER = "omnimarket.nodes.node_overlay_setting_set_effect"

#: Reads the newest store record of one overlay within this many seconds; None when the store holds none.
ReadRecord = Callable[[str, float], Mapping[str, Any] | None]
RunSetter = Callable[[list[str], float], "subprocess.CompletedProcess[str]"]


def _read_record(overlay_id: str, timeout_s: float) -> Mapping[str, Any] | None:
    # Imported here: the settings command pulls in the store's bus clients, which only a host under its floor needs.
    from omnimarket.handlers.settings.settings_cli import open_live_settings_table

    table = open_live_settings_table()[0]

    async def read() -> Mapping[str, Any] | None:
        return await asyncio.wait_for(table.read_current(overlay_id), timeout_s)

    return asyncio.run(read())


def _run_setter(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, check=False, timeout=timeout_s
    )


def _one_cell(text: str) -> str:
    """The reason goes into one ledger row cell: one line, no cell separator."""
    return " ".join(text.replace("|", "/").split())[:200]


class LaneCapSettingsStore:
    """``read`` and ``set`` of one host row's ``cap``; every failure is a :class:`LaneCapStoreError` saying why."""

    def __init__(
        self,
        *,
        read_record: ReadRecord = _read_record,
        run_setter: RunSetter = _run_setter,
    ) -> None:
        self._read_record = read_record
        self._run_setter = run_setter

    def _timeout(self, name: str) -> float:
        document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        return float(document["lane_cap_store"][name])

    def read(self, host_name: str) -> LaneCap:
        try:
            record = self._read_record(
                _CAP_OVERLAY, self._timeout("read_timeout_seconds")
            )
        except Exception as exc:  # any store or bus failure is said in the alarm
            raise LaneCapStoreError(
                _one_cell(f"the store was not read ({type(exc).__name__}: {exc})")
            ) from exc
        document = (record or {}).get("document")
        rows = document.get("hosts") if isinstance(document, dict) else None
        found = [
            row
            for row in rows or []
            if isinstance(row, dict) and row.get("name") == host_name
        ]
        if record is None or len(found) != 1:
            raise LaneCapStoreError(
                f"the store holds no one {_CAP_OVERLAY} row for {host_name}"
            )
        cap = found[0].get("cap")
        return LaneCap(
            cap=cap if isinstance(cap, int) else None,
            revision=int(record.get("revision") or 0),
        )

    def set(self, host_name: str, cap: int, expected_revision: int) -> None:
        argv = [
            sys.executable,
            "-m",
            _SETTER,
            "--overlay",
            _CAP_OVERLAY,
            "--key",
            f"hosts.{host_name}.cap",
            "--value-json",
            str(cap),
            "--actor",
            NODE_NAME,
            "--expect-revision",
            str(expected_revision),
        ]
        try:
            done = self._run_setter(argv, self._timeout("write_timeout_seconds"))
        except (OSError, subprocess.SubprocessError) as exc:
            raise LaneCapStoreError(
                _one_cell(f"the cap write did not finish ({type(exc).__name__})")
            ) from exc
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or [""])[-1]
            raise LaneCapStoreError(
                _one_cell(f"the cap write exited {done.returncode}: {last}")
            )


#: Holds no connection: the store is opened when a volume is under its floor.
_SETTINGS_CAP_STORE = LaneCapSettingsStore()


class HandlerLabDiskWatermark:
    """Take one reading; ``usage``, ``now``, ``home``, the class reader and the publisher are injected so a test names its own.

    The reading file keeps the shape placement reads. When the overlay declares ``reading``, the run also measures the
    consumers by class and publishes one ``ModelHostDiskRead`` on the overlay's read topic, or one typed
    ``ModelHostDiskReadFailed`` on its failed topic (``dry_run`` measures and publishes nothing).
    """

    def __init__(
        self,
        *,
        usage: Callable[[str], Usage] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        home: Path | None = None,
        classes: HostDiskClassReader | None = None,
        publisher: ProtocolHostDiskPublisher | None = None,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
        environ: Mapping[str, str] | None = None,
        inodes: Callable[[str], InodeUsage] | None = None,
        inode_appender: ProtocolReadingAppender | None = None,
        cleanup_units: Callable[[], Sequence[tuple[str, tuple[str, ...]]]]
        | None = None,
        open_channel: OpenChannel = lambda _timeout: None,
        mounts: Callable[[], str] | None = None,
        cap_store: ProtocolLaneCapStore = _SETTINGS_CAP_STORE,
        floors: VolumeFloorsReader | None = None,
    ) -> None:
        self.usage = usage if usage is not None else (lambda path: disk_usage(path))
        self.now = now
        self.home = home if home is not None else Path.home()
        self.classes = classes if classes is not None else HostDiskClassReader()
        self.publisher = publisher
        self.new_id = new_id
        self.environ = environ if environ is not None else os.environ
        self.inodes = inodes if inodes is not None else inode_usage
        self.inode_appender = inode_appender
        # The dead cleanup units of this host's user manager and the system manager (OMN-26097); a test names its own.
        self.cleanup_units = cleanup_units
        # The command line gives the real alert channel; a caller that gives none posts nothing.
        self.open_channel = open_channel
        self.mounts = mounts if mounts is not None else _mounts
        # The settings store is opened only for a volume under its floor; a volume no larger than the floor (the drill's) is
        # never judged.
        self.cap_store = cap_store
        # The stored free space floor of each host's volumes (OMN-28167); read when a reading is taken.
        self.floors = floors if floors is not None else (lambda: read_volume_floors())

    def _floor_gb(self, host_name: str) -> float:
        """The host's stored free space floor; with none stored, or a store that cannot be read, no reading is taken."""
        setting = VOLUME_FLOOR_SETTING.format(host=host_name)
        try:
            stored = {h.name: h.free_floor_gb for h in self.floors().hosts}
        except Exception as exc:  # any read failure is one fact: no floor to judge by
            raise WatermarkRefusalError(
                f"{setting} could not be read from the settings store ({type(exc).__name__}: {exc})"
            ) from None
        floor_gb = stored.get(host_name)
        if floor_gb is None:
            raise WatermarkRefusalError(
                f"host {host_name} has no free space floor: set {setting} in the settings store"
            )
        return floor_gb

    def _dead_units(
        self, reading_file: Path, persist: bool
    ) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """Without a run history a unit that failed every run read as alive (OMN-28174)."""
        if self.cleanup_units is not None:
            return tuple(self.cleanup_units())
        return tuple(
            dead
            for user in (False, True)
            for dead in check_cleanup_units(
                user=user,
                history_path=_runs_file(reading_file, user),
                record_history=persist,
            )
        )

    def handle(
        self, request: ModelLabDiskWatermarkRequest
    ) -> ModelLabDiskWatermarkGrowthReading:
        overlay = load_overlay(request.overlay_file)
        row = host_row(overlay, request.host_name)
        floor_gb = self._floor_gb(row.name)
        check_floor_above_admission(row, floor_gb)
        system_floor_gb = load_volume_floor(overlay.volume_floor).free_floor_gb

        def floor_of(path: str) -> float:
            """The floor a volume is projected against: the system drive's is the volume floor, not the host's."""
            return system_floor_gb if path == SYSTEM_VOLUME else floor_gb

        reading_file = expand(row.reading_file, self.home)
        settings = overlay.reading
        correlation_id = request.correlation_id or self.new_id()
        volumes: list[ModelVolumeReading] = []
        usages: list[tuple[str, Usage]] = []
        for volume in row.volumes:
            try:
                usage = self.usage(volume.path)
            except OSError as exc:
                if settings is not None and not request.dry_run:
                    self._publish_failed(
                        settings,
                        row.name,
                        correlation_id,
                        "volume_unreadable",
                        f"{volume.path} unreadable ({type(exc).__name__})",
                    )
                raise
            usages.append((volume.path, usage))
            percent = 100.0 * usage.used / usage.total if usage.total else 0.0
            volumes.append(
                ModelVolumeReading(
                    path=volume.path,
                    total_bytes=usage.total,
                    free_bytes=usage.free,
                    used_percent=round(percent, 2),
                    warn_percent=volume.warn_percent,
                    page_percent=volume.page_percent,
                    # The host floor never judges the system drive: that one pages under the volume floor, which, as for
                    # the lane cap, judges no volume it could never fill.
                    level="ok"
                    if volume.path == SYSTEM_VOLUME
                    and usage.total <= system_floor_gb * _GIB
                    else level_of(usage.free, floor_of(volume.path)),
                )
            )
        worst = max((v.level for v in volumes), key=LEVEL_ORDER.index)
        # Paged volumes lead, the one with the least free space first: the PAGE line names the first.
        volumes.sort(key=lambda v: (0, v.free_bytes) if v.level == "page" else (1, 0))
        growth: tuple[ModelVolumeGrowth, ...] = ()
        growth_paged = False
        if row.growth is not None:
            growth, growth_paged = self._growth(
                row, row.growth, reading_file, usages, not request.dry_run, floor_gb
            )
        declaration = load_inode_alarm()
        inode_readings, inodes_unread = read_inodes(
            tuple(volume.path for volume in row.volumes), declaration, self.inodes
        )
        inode_alarms = raise_alarms(
            row.name,
            inode_readings,
            declaration,
            now=self.now(),
            appender=self.inode_appender
            or build_appender(declaration, row.name, self.environ),
            state_file=reading_file.with_name(f"{reading_file.name}.inode-alarm.json"),
            persist=not request.dry_run,
        )
        dead_units = self._dead_units(reading_file, not request.dry_run)
        reading = ModelLabDiskWatermarkGrowthReading(
            host_name=row.name,
            read_at=self.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            level=worst,
            paged=worst == "page",
            volumes=tuple(volumes),
            free_floor_gb=floor_gb,
            system_free_floor_gb=system_floor_gb,
            reading_file=str(reading_file),
            written=not request.dry_run,
            growth=growth,
            growth_paged=growth_paged,
            inodes=inode_readings,
            inode_alarms=inode_alarms,
            inodes_unread=inodes_unread,
            dead_cleanup_units=tuple(
                ModelDeadCleanupUnit(unit=name, reasons=tuple(why))
                for name, why in dead_units
            ),
            cleanup_units_status=status_line(dead_units),
        )
        route = self._alarm_route(row)
        early: tuple[ModelDiskAlarm, ...] = ()
        floor: list[DiskFault] = []
        floor_seconds = 0.0
        if not request.dry_run:
            self._write(reading_file, reading)
            # Before the class scan, so a run the start timeout ends inside it has still raised a volume past its mark
            # (OMN-28174). With no scan declared the one alarm call below is already ahead of nothing.
            if settings is not None:
                early = self._mark_alarms(row, reading, reading_file, route, floor_of)
            # OMN-28167: after the mark alarms, which must not wait for the store, and before the scan.
            # A run with no ledger route (by hand) could not say what it did, so it lowers nothing.
            if route.appender is not None:
                started = time.monotonic()
                floor, floor_alarms = self._volume_floor(
                    overlay, row, reading, reading_file, route, self.cap_store
                )
                floor_seconds = time.monotonic() - started
                early += floor_alarms
            # Before the class scan: the start timeout ends a run inside the scan, and such a run must still count in its
            # day and judge the day before (OMN-28174).
            self._disk_day(row, reading, reading_file, route)
        if settings is None:
            return reading.model_copy(
                update={
                    "disk_alarms": self._disk_alarms(
                        row,
                        reading,
                        None,
                        reading_file,
                        not request.dry_run,
                        route,
                        floor,
                        floor_of,
                    )
                }
            )
        # The reading file is written first: the class scan walks whole caches and must never delay the level
        # placement reads (the unit's start timeout is the contract's, and is not widened for it).
        host_disk = self._host_disk(
            row,
            settings,
            usages,
            correlation_id,
            request.dry_run,
            # The time the cap step took comes out of the scan's share of the unit's start timeout.
            budget_seconds=None
            if request.budget_seconds is None
            else max(1.0, request.budget_seconds - floor_seconds),
            entry_cache_file=reading_file.with_name(
                f"{reading_file.name}.uv-entries.json"
            ),
        )
        return reading.model_copy(
            update={
                "host_disk": host_disk,
                "disk_alarms": _with_early(
                    self._disk_alarms(
                        row,
                        reading,
                        host_disk,
                        reading_file,
                        not request.dry_run,
                        route,
                        floor,
                        floor_of,
                    ),
                    early,
                ),
                "scan_skipped": tuple(
                    ModelClassScanSkip(class_name=name, skipped_entries=count)
                    for name, count in self.classes.skipped_by_class()
                ),
            }
        )

    def _alarm_route(self, row: ModelWatermarkHost) -> _AlarmRoute:
        """The ledger appender and the alert channel of this run's alarms and day verdict."""
        declared = load_disk_alarm()
        appender = self.inode_appender or build_appender(
            declared, row.name, self.environ
        )
        # A run by hand has no ledger route, and it posts nothing either.
        channel = self.open_channel(declared.post_timeout_seconds) if appender else None
        return _AlarmRoute(declared, appender, channel)

    def _disk_alarms(
        self,
        row: ModelWatermarkHost,
        reading: ModelLabDiskWatermarkGrowthReading,
        host_disk: ModelHostDiskRead | ModelHostDiskReadFailed | None,
        reading_file: Path,
        persist: bool,
        route: _AlarmRoute,
        floor: Sequence[DiskFault],
        floor_of: Callable[[str], float],
    ) -> tuple[ModelDiskAlarm, ...]:
        """One ledger row per fault of this run: a volume under its floor, a full volume, a volume about to be full, a dead cleanup unit (OMN-28171)."""
        declared, now = route.declared, self.now()
        span = declared.min_span_minutes
        volume_file = reading_file.with_name(f"{reading_file.name}.volume-history.json")
        class_file = reading_file.with_name(f"{reading_file.name}.class-history.json")
        volumes, folders = load_history(volume_file), load_history(class_file)
        sizes: dict[str, int] = {}
        unread: list[str] = [root.name for root in row.class_roots]
        if isinstance(host_disk, ModelHostDiskRead):
            sizes = {
                c.class_name: c.total_bytes
                for c in host_disk.classes
                if c.status == "read"
            }
            unread = [c.class_name for c in host_disk.classes if c.status != "read"]
        faults = [
            *floor,
            *volume_faults(
                row.name,
                reading.volumes,
                baseline_of(volumes, now, span),
                now,
                declared.horizon_hours,
                grower(baseline_of(folders, now, span), sizes, unread),
                floor_of,
            ),
            *drop_faults(
                row.name,
                reading.volumes,
                volumes,
                folders,
                sizes,
                unread,
                now,
                row.sudden_drop,
            ),
            *(
                DiskFault(
                    f"cleanup:{dead.unit}",
                    f"cleanup unit {dead.unit} on {row.name} is dead: {', '.join(dead.reasons)}",
                )
                for dead in reading.dead_cleanup_units
            ),
            *undeclared_volume_faults(
                row.name, self.mounts(), (volume.path for volume in row.volumes)
            ),
        ]
        if persist:
            free = {volume.path: volume.free_bytes for volume in reading.volumes}
            remember(volume_file, volumes, now, free, span)
            if sizes:
                remember(class_file, folders, now, sizes, span)
        return raise_disk_alarms(
            row.name,
            faults,
            declared,
            now=now,
            appender=route.appender,
            state_file=reading_file.with_name(f"{reading_file.name}.disk-alarm.json"),
            persist=persist,
            channel=route.channel,
        )

    def _mark_alarms(
        self,
        row: ModelWatermarkHost,
        reading: ModelLabDiskWatermarkGrowthReading,
        reading_file: Path,
        route: _AlarmRoute,
        floor_of: Callable[[str], float],
    ) -> tuple[ModelDiskAlarm, ...]:
        """The alarms of the volumes under their floor, naming folders from the last completed scan (OMN-28174)."""
        declared, now = route.declared, self.now()
        folders = load_history(
            reading_file.with_name(f"{reading_file.name}.class-history.json")
        )
        baseline = baseline_of(folders, now, declared.min_span_minutes)
        scanned_at, sizes = folders[-1] if folders else (None, {})
        folder = grower(
            baseline,
            sizes,
            [root.name for root in row.class_roots if root.name not in sizes],
        )
        if scanned_at is not None:
            folder += (
                f" (as of the last completed scan, {scanned_at:%Y-%m-%dT%H:%M:%SZ})"
            )
        faults = volume_faults(
            row.name,
            reading.volumes,
            None,
            now,
            declared.horizon_hours,
            folder,
            floor_of,
        )
        return raise_disk_alarms(
            row.name,
            faults,
            declared,
            now=now,
            appender=route.appender,
            state_file=reading_file.with_name(f"{reading_file.name}.disk-alarm.json"),
            persist=True,
            channel=route.channel,
            judged="mark:",
        )

    def _volume_floor(
        self,
        overlay: ModelLabDiskWatermarkOverlay,
        row: ModelWatermarkHost,
        reading: ModelLabDiskWatermarkGrowthReading,
        reading_file: Path,
        route: _AlarmRoute,
        store: ProtocolLaneCapStore,
    ) -> tuple[list[DiskFault], tuple[ModelDiskAlarm, ...]]:
        """Lower the lane cap for a volume under its free floor and raise what was done, before the scan (OMN-28167)."""
        faults = floor_faults(
            row.name,
            reading.volumes,
            load_volume_floor(overlay.volume_floor),
            store=store,
            now=self.now(),
            state_file=reading_file.with_name(f"{reading_file.name}.volume-floor.json"),
            persist=True,
        )
        return faults, raise_disk_alarms(
            row.name,
            faults,
            route.declared,
            now=self.now(),
            appender=route.appender,
            state_file=reading_file.with_name(f"{reading_file.name}.disk-alarm.json"),
            persist=True,
            channel=route.channel,
            judged="floor",
        )

    def _disk_day(
        self,
        row: ModelWatermarkHost,
        reading: ModelLabDiskWatermarkGrowthReading,
        reading_file: Path,
        route: _AlarmRoute,
    ) -> None:
        """Note this reading in the host's day, and judge yesterday on the one host whose row says so (OMN-28174)."""
        rules, now = load_rules(), self.now()
        runs = {
            **last_runs(_runs_file(reading_file, False)),
            **last_runs(_runs_file(reading_file, True)),
        }
        dead = (unit.unit for unit in reading.dead_cleanup_units)
        note_day(day_file(reading_file), now, reading, dead, runs, rules)
        if row.day_verdict is not None:
            run_day_verdict(
                row.day_verdict,
                route.declared.lane,
                rules,
                now=now,
                read=read_host_days(row.day_verdict, row.name, reading_file, self.home),
                state_file=reading_file.with_name(
                    f"{reading_file.name}.day-verdicts.json"
                ),
                appender=route.appender,
                channel=route.channel,
            )

    def _host_disk(
        self,
        row: ModelWatermarkHost,
        settings: ModelHostDiskReadingSettings,
        usages: list[tuple[str, Usage]],
        correlation_id: str,
        dry_run: bool,
        *,
        budget_seconds: float | None = None,
        entry_cache_file: Path | None = None,
    ) -> ModelHostDiskRead | ModelHostDiskReadFailed:
        classes = self.classes.read_classes(
            row,
            settings,
            budget_seconds=budget_seconds,
            entry_cache_file=entry_cache_file,
            persist_entry_cache=not dry_run,
        )
        read = ModelHostDiskRead(
            correlation_id=correlation_id,
            host_name=row.name,
            read_at=self.now(),
            volumes=tuple(
                ModelHostDiskVolume(
                    path=path,
                    total_bytes=usage.total,
                    free_bytes=usage.free,
                    used_bytes=usage.used,
                    total_inodes=usage.total_inodes,
                    used_inodes=usage.used_inodes,
                )
                for path, usage in usages
            ),
            classes=classes,
        )
        excess = self._class_sizes_exceed_volume(row, settings, read)
        if excess:
            return self._publish_failed(
                settings,
                row.name,
                correlation_id,
                "class_sizes_exceed_volume",
                excess,
                dry_run=dry_run,
            )
        if dry_run:
            return read
        try:
            self._publisher(settings).publish(settings.read_topic, read)
        except Exception as exc:
            return self._publish_failed(
                settings,
                row.name,
                correlation_id,
                "publish_refused",
                f"{settings.read_topic}: {type(exc).__name__}: {exc}",
            )
        return read

    def _publisher(
        self, settings: ModelHostDiskReadingSettings
    ) -> ProtocolHostDiskPublisher:
        if self.publisher is not None:
            return self.publisher
        return LaneBusHostDiskPublisher(settings.bus_lane, workspace_root(self.environ))

    def _class_sizes_exceed_volume(
        self,
        row: ModelWatermarkHost,
        settings: ModelHostDiskReadingSettings,
        read: ModelHostDiskRead,
    ) -> str:
        """The first volume whose read filesystem classes add up to more than its used bytes plus the tolerance, else ''.

        A class holds a share of a volume, so a sum above the volume's used bytes is a reading that cannot be true:
        it is refused, never published. A root on no declared volume, or on another filesystem than the volume its path
        falls under (a RAM filesystem mounted below the root volume), has nothing to be checked against and is skipped.
        """
        used = {volume.path: volume.used_bytes for volume in read.volumes}
        sums: dict[str, int] = {}
        roots: dict[str, str] = {root.name: root.path for root in row.class_roots}
        for reading in read.classes:
            if reading.class_name not in FILESYSTEM_CLASSES or reading.status != "read":
                continue
            root_path = roots[reading.class_name]
            volume = volume_for(root_path, tuple(used))
            if volume is not None and _same_filesystem(root_path, volume):
                sums[volume] = sums.get(volume, 0) + reading.total_bytes
        for volume, total in sums.items():
            allowed = used[volume] * (1 + settings.tolerance_percent / 100)
            if total > allowed:
                return (
                    f"{volume}: classes hold {total} bytes, volume used {used[volume]} bytes, "
                    f"tolerance {settings.tolerance_percent:g}%"
                )
        return ""

    def _publish_failed(
        self,
        settings: ModelHostDiskReadingSettings,
        host_name: str,
        correlation_id: str,
        reason: FailureReason,
        detail: str,
        *,
        dry_run: bool = False,
    ) -> ModelHostDiskReadFailed:
        failed = ModelHostDiskReadFailed(
            correlation_id=correlation_id,
            host_name=host_name,
            read_at=self.now(),
            reason=reason,
            detail=detail,
        )
        if dry_run:
            return failed
        try:
            self._publisher(settings).publish(settings.failed_topic, failed)
        except Exception as exc:
            return failed.model_copy(
                update={
                    "detail": f"{detail}; the failed event was not published either "
                    f"({type(exc).__name__})"
                }
            )
        return failed

    def _growth(
        self,
        row: ModelWatermarkHost,
        settings: ModelWatermarkGrowth,
        reading_file: Path,
        usages: list[tuple[str, Usage]],
        persist: bool,
        floor_gb: float,
    ) -> tuple[tuple[ModelVolumeGrowth, ...], bool]:
        """The growth of each volume against the host's free space floor, read from a baseline at least min-span old.

        The reading file is overwritten on every tick, so the previous tick is often younger than the declared minimum
        span and would never make a rate. The history file beside it keeps the newest reading that is at least that old
        (and every newer one), so a short unit interval still measures a long fall (OMN-21663). A missing or damaged
        history means no growth yet. ``growth_paged`` is True when a volume other than the system drive reaches the floor within
        the horizon; the system drive's hours to the floor are left empty.
        """
        now = self.now()
        history_file = reading_file.with_name(
            f"{reading_file.name}.growth-history.json"
        )
        entries = load_history(history_file)
        current = (now, {path: usage.free for path, usage in usages})
        old_enough = [
            entry
            for entry in entries
            if now - entry[0] >= timedelta(minutes=settings.min_span_minutes)
        ]
        floor_bytes = floor_gb * _GIB
        growth: list[ModelVolumeGrowth] = []
        if old_enough:
            baseline = max(old_enough, key=lambda entry: entry[0])
            for path, usage in usages:
                if path not in baseline[1]:
                    continue
                result = volume_growth(
                    baseline[0],
                    baseline[1][path],
                    now,
                    usage.free,
                    floor_bytes,
                    settings.min_span_minutes,
                )
                if result is not None:
                    # The system drive runs to no hour of the host floor, so its growth pages no one.
                    if path == SYSTEM_VOLUME:
                        result = result.model_copy(update={"hours_to_floor": None})
                    growth.append(result.model_copy(update={"path": path}))
            kept = [entry for entry in entries if entry[0] >= baseline[0]]
        else:
            kept = [entry for entry in entries if entry[0] <= now]
        if persist:
            self._write_text(
                history_file, dump_history([*kept, current][-HISTORY_LIMIT:])
            )
        growth_paged = any(
            item.hours_to_floor is not None
            and item.hours_to_floor <= settings.page_hours_to_floor
            for item in growth
        )
        return tuple(growth), growth_paged

    def _write(self, target: Path, reading: ModelLabDiskWatermarkGrowthReading) -> None:
        # The growth fields are the run's result and never part of the file: the file is the contract's own model.
        if reading.free_floor_gb is not None:
            self._write_text(_floor_file(target), f"{reading.free_floor_gb}\n")
        if reading.system_free_floor_gb is not None:
            self._write_text(
                _system_floor_file(target), f"{reading.system_free_floor_gb}\n"
            )
        text = json.dumps(
            reading.model_dump(
                exclude={
                    "host_disk",
                    "free_floor_gb",
                    "system_free_floor_gb",
                    "growth",
                    "growth_paged",
                    "inodes",
                    "disk_alarms",
                    "inode_alarms",
                    "inodes_unread",
                    "scan_skipped",
                    "dead_cleanup_units",
                    "cleanup_units_status",
                }
            ),
            indent=2,
        )
        self._write_text(target, text + "\n")

    def _write_text(self, target: Path, text: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=".reading-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(name, target)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
