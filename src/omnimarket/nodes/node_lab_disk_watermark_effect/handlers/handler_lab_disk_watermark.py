# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read each declared volume against its marks, write the reading file, report the worst level."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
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
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_snapshot_overlay,
)
from omnimarket.models.model_host_disk_reading import (
    FILESYSTEM_CLASSES,
    DiskClassName,
    FailureReason,
    ModelDiskClassReading,
    ModelHostDiskRead,
    ModelHostDiskReadFailed,
    ModelHostDiskVolume,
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
    ProtocolHostDiskPublisher,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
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
    ModelJobReadingSettings,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkOverlay,
    ModelLabDiskWatermarkReading,
    ModelLabDiskWatermarkRequest,
    ModelLabDiskWatermarkSchedule,
    ModelVolumeGrowth,
    ModelVolumeReading,
    ModelWatermarkGrowth,
    ModelWatermarkHost,
    ModelWatermarkVolume,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.protocols.protocol_host_disk_folder_checks import (
    ProtocolHeldPaths,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

NODE_NAME = "node_lab_disk_watermark_effect"
_GIB = 1024**3
OVERLAY_ENV = "ONEX_LAB_DISK_WATERMARK_OVERLAY"
CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"
LEVEL_ORDER: tuple[Level, ...] = ("ok", "warn", "page")

if TYPE_CHECKING:
    from omnimarket.protocols.protocol_ledger_rows_reader import (
        ProtocolLedgerRowsReader,
    )

_LANE_CELL = re.compile(r"\| lane=([^ |]+)")
_LANES_PER_QUERY = 40
_ROW_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) \| TERMINAL \|")


class WatermarkRefusalError(ValueError):
    """The overlay lacks the host, or is unreadable."""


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


def level_of(used_percent: float, volume: ModelWatermarkVolume) -> Level:
    if used_percent >= volume.page_percent:
        return "page"
    if used_percent >= volume.warn_percent:
        return "warn"
    return "ok"


def check_page_mark_above_floor(
    row: ModelWatermarkHost, volume: ModelWatermarkVolume, usage: Usage
) -> None:
    """Refuse a page mark that is not above the host's admission floor: the page must come first."""
    free_at_page_gb = usage.total * (100 - volume.page_percent) / 100 / 1024**3
    if free_at_page_gb <= row.admission_floor_gb:
        raise WatermarkRefusalError(
            f"{row.name}: {volume.path} page mark {volume.page_percent}% leaves "
            f"{free_at_page_gb:.1f} GB free, not above the {row.admission_floor_gb:g} GB admission floor"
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


def read_paged_volumes(
    host_name: str, environ: Mapping[str, str] | None = None, home: Path | None = None
) -> tuple[str, ...]:
    """One line per volume of the host's reading file that is past its page mark: the mount, what is free, what
    is needed to get back under the mark, and the setting that holds the mark (OMN-28162)."""
    found = _read_reading_file(host_name, environ, home)
    if found is None:
        return ()
    listed = found[1].get("volumes")
    lines: list[str] = []
    for item in listed if isinstance(listed, list) else []:
        volume = ModelVolumeReading.model_validate(item)
        if volume.level != "page":
            continue
        total, over = volume.total_bytes, volume.used_percent - volume.page_percent
        lines.append(
            f"{volume.path} has {volume.free_bytes / _GIB:.1f} GiB free, {volume.used_percent:.1f}% used of "
            f"{total / _GIB:.1f} GiB, limit {volume.page_percent}%, needs {max(0.0, over) / 100 * total / _GIB:.1f} GiB "
            f"more free (setting {NODE_NAME} hosts[{host_name}].volumes[{volume.path}].page_percent)"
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
        ledger_rows_from: Callable[
            [Mapping[str, str]], ProtocolLedgerRowsReader
        ] = SubprocessLedgerRowsReader,
        monotonic: Callable[[], float] = time.monotonic,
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
        self.ledger_rows_from = ledger_rows_from
        self.monotonic = monotonic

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
            check_page_mark_above_floor(row, volume, usage)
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
                    level=level_of(percent, volume),
                )
            )
        worst = max((v.level for v in volumes), key=LEVEL_ORDER.index)
        growth: tuple[ModelVolumeGrowth, ...] = ()
        growth_paged = False
        if row.growth is not None:
            growth, growth_paged = self._growth(
                row, row.growth, reading_file, usages, not request.dry_run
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
        if not request.dry_run:
            self._write(reading_file, reading)
            # Before the class scan, so a run the start timeout ends inside it has still raised a volume past its mark
            # (OMN-28174). With no scan declared the one alarm call below is already ahead of nothing.
            if settings is not None:
                early = self._mark_alarms(row, reading, reading_file, route)
            # Before the class scan: the start timeout ends a run inside the scan, and such a run must still count in its
            # day and judge the day before (OMN-28174).
            self._disk_day(row, reading, reading_file, route)
        if settings is None:
            return reading.model_copy(
                update={
                    "disk_alarms": self._disk_alarms(
                        row, reading, None, reading_file, not request.dry_run, route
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
            budget_seconds=request.budget_seconds,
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
    ) -> tuple[ModelDiskAlarm, ...]:
        """One ledger row per fault of this run: a full volume, a volume about to be full, a dead cleanup unit (OMN-28171)."""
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
            *volume_faults(
                row.name,
                reading.volumes,
                baseline_of(volumes, now, span),
                now,
                declared.horizon_hours,
                grower(baseline_of(folders, now, span), sizes, unread),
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
    ) -> tuple[ModelDiskAlarm, ...]:
        """The alarms of the volumes past their page mark, naming folders from the last completed scan (OMN-28174)."""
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
        ended: tuple[str, ...] = ()
        open_jobs: tuple[str, ...] = ()
        if settings.job_reading is not None:
            classes, ended, open_jobs = self._read_jobs(
                row, settings.job_reading, classes
            )
            classes = self._on_volumes(row, classes, tuple(p for p, _ in usages))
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
            ended_jobs=ended,
            open_jobs=open_jobs,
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

    def _read_jobs(
        self,
        row: ModelWatermarkHost,
        settings: ModelJobReadingSettings,
        classes: tuple[ModelDiskClassReading, ...],
    ) -> tuple[tuple[ModelDiskClassReading, ...], tuple[str, ...], tuple[str, ...]]:
        """The classes with each unheld folder's own work filled in, and the ended and open jobs.

        An unread ledger reports no job ended and leaves every folder unchecked, so the fill rule takes nothing.
        """
        roots: dict[str, Path] = {
            root.name: Path(root.path) / (root.entries_subdir or "")
            for root in row.class_roots
        }
        names = tuple(
            group.package
            for reading in classes
            if reading.class_name in settings.classes and reading.status == "read"
            for group in reading.groups
        )
        found = self.jobs(names, settings)
        if found is None:
            return classes, (), ()
        works: dict[DiskClassName, dict[str, bool | None]] = {
            reading.class_name: self.own_works(
                roots[reading.class_name],
                tuple(g.package for g in reading.groups if not g.held_copies),
                settings,
            )
            for reading in classes
            if reading.class_name in settings.classes and reading.status == "read"
        }
        checked = tuple(
            reading.model_copy(
                update={
                    "groups": tuple(
                        group.model_copy(
                            update={
                                "own_work": works[reading.class_name][group.package]
                            }
                        )
                        if not group.held_copies
                        else group
                        for group in reading.groups
                    )
                }
            )
            if reading.class_name in works
            else reading
            for reading in classes
        )
        return checked, found[0], found[1]

    @staticmethod
    def _on_volumes(
        row: ModelWatermarkHost,
        classes: tuple[ModelDiskClassReading, ...],
        volume_paths: tuple[str, ...],
    ) -> tuple[ModelDiskClassReading, ...]:
        """Each class with the declared volume its entries lie on, so the fill rule judges every volume (OMN-28167).

        A root on no declared volume, or on another filesystem than the volume its path falls under, states none.
        """
        roots: dict[str, str] = {
            root.name: str(Path(root.path) / (root.entries_subdir or ""))
            for root in row.class_roots
        }
        placed: list[ModelDiskClassReading] = []
        for reading in classes:
            root = roots.get(reading.class_name)
            volume = None if root is None else volume_for(root, volume_paths)
            if root and volume is not None and _same_filesystem(root, volume):
                reading = reading.model_copy(update={"volume_path": volume})
            placed.append(reading)
        return tuple(placed)

    # OMN-28167: which jobs ended or are open, and which folders hold own work.
    @staticmethod
    def job_of(name: str, job_name_patterns: tuple[str, ...]) -> str:
        """The job name a folder name carries, or "" when no pattern matches."""
        for pattern in job_name_patterns:
            match = re.fullmatch(pattern, name)
            if match is not None:
                return match.group("job")
        return ""

    @staticmethod
    def own_work_verdict(
        scan_complete: bool,
        repos: tuple[tuple[bool, int, int, int], ...],
        loose_files: bool = False,
    ) -> bool | None:
        """Whether a folder holds own work, from the git repositories found under it.

        Each repo is (readable, changed, untracked, unpushed). True when any readable repo has a count above zero.
        Otherwise None (not known) when the scan was not complete or any repo was not readable. Otherwise False.
        No repo at all, loose files, and a complete scan is None: the files were not checked.
        No repo at all, no loose files, and a complete scan is False.
        """
        for readable, changed, untracked, unpushed in repos:
            if readable and (changed > 0 or untracked > 0 or unpushed > 0):
                return True
        if not scan_complete:
            return None
        for readable, *_ in repos:
            if not readable:
                return None
        if not repos and loose_files:
            return None
        return False

    @staticmethod
    def ended_and_open_jobs(
        terminal_lanes: tuple[str, ...], claims: tuple[tuple[str, str], ...]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """(ended job names, open job names), each sorted and without repeats.

        ``claims`` are the open claims as (lane, ticket) pairs. Open names are every non-blank lane and every
        non-blank ticket of the claims. Ended names are the non-blank terminal lanes that are not an open name.
        """
        open_names = set()
        for lane, ticket in claims:
            if lane.strip():
                open_names.add(lane)
            if ticket.strip():
                open_names.add(ticket)
        ended_names = {
            lane for lane in terminal_lanes if lane.strip() and lane not in open_names
        }
        return tuple(sorted(ended_names)), tuple(sorted(open_names))

    @staticmethod
    def _git(repository: Path, timeout: float, *args: str) -> str:
        """One read-only git question: no inherited location, no index write, no hook, no discovery above the folder."""
        env = scrub_git_location_env()
        env.update(
            GIT_OPTIONAL_LOCKS="0",
            GIT_TERMINAL_PROMPT="0",
            GIT_NO_LAZY_FETCH="1",
            GIT_CEILING_DIRECTORIES=str(repository.parent),
        )
        return subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
            timeout=timeout,
        ).stdout.strip()

    @staticmethod
    def read_repo_work(
        repository: Path, folder: Path, timeout: float
    ) -> tuple[bool, int, int, int]:
        """(readable, changed, untracked, unpushed) of one repository found under ``folder``.

        Every ref counts when the git directory goes away with the folder; a linked work tree of a clone that stays
        counts only the commits of its own HEAD.
        """
        try:
            common = Path(
                HandlerLabDiskWatermark._git(
                    repository,
                    timeout,
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                )
            ).resolve()
            changed = untracked = 0
            if (
                HandlerLabDiskWatermark._git(
                    repository, timeout, "rev-parse", "--is-bare-repository"
                )
                != "true"
            ):
                lines = HandlerLabDiskWatermark._git(
                    repository,
                    timeout,
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                    "--ignore-submodules=none",
                ).splitlines()
                untracked = sum(1 for line in lines if line.startswith("??"))
                changed = len(lines) - untracked
            owns_git_data = common.is_relative_to(folder.resolve())
            revisions = ["--all"] if owns_git_data else []
            try:
                HandlerLabDiskWatermark._git(
                    repository, timeout, "rev-parse", "--verify", "--quiet", "HEAD"
                )
                revisions.append("HEAD")
            except subprocess.CalledProcessError:
                pass
            unpushed = (
                int(
                    HandlerLabDiskWatermark._git(
                        repository,
                        timeout,
                        "rev-list",
                        "--count",
                        *revisions,
                        "--not",
                        "--remotes",
                    )
                )
                if revisions
                else 0
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return False, 0, 0, 0
        clear = not (changed or untracked or unpushed)
        if (
            clear
            and owns_git_data
            and HandlerLabDiskWatermark.has_tree_elsewhere(common, folder)
        ):
            return False, 0, 0, 0
        return True, changed, untracked, unpushed

    @staticmethod
    def has_tree_elsewhere(common: Path, folder: Path) -> bool:
        """Whether the git directory ``common`` registers a linked work tree that is not inside ``folder``.

        Such a tree's index and HEAD lie in ``common``, so removing the folder would take its staged work, which the
        walk of the folder never reads. A tree that is gone or a registry that cannot be read counts too.
        """
        registry = common / "worktrees"
        try:
            if not registry.is_dir():
                return False
            for entry in registry.iterdir():
                named = (entry / "gitdir").read_text(encoding="utf-8").strip()
                marker = (entry / named).resolve()
                if not marker.is_file() or not marker.is_relative_to(folder.resolve()):
                    return True
        except (OSError, ValueError):
            return True
        return False

    def jobs(
        self, folder_names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
        """(ended, open) job names for the folders, or None when the ledger could not be read."""
        found = self._job_rows(folder_names, settings)
        if found is None:
            return None
        terminal, claims = found
        lanes = tuple(
            cell[1]
            for line in terminal
            if (cell := _LANE_CELL.search(line)) is not None
        )
        return self.ended_and_open_jobs(lanes, claims)

    def _job_rows(
        self, folder_names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None:
        """(TERMINAL rows of the folders' jobs, open claims), or None when the ledger could not be read."""
        rows = self.ledger_rows_from(self.environ)
        lanes = sorted(
            {self.job_of(n, settings.job_name_patterns) or n for n in folder_names}
        )
        try:
            claims = tuple(
                (cells.get("lane", ""), cells.get("ticket", ""))
                for cells in (
                    dict(w.split("=", 1) for w in line.split() if "=" in w)
                    for line in rows.open_claims(
                        reader=settings.ledger_reader,
                        window_hours=settings.ledger_window_hours,
                    )
                    if line.startswith("OPEN-CLAIM ")
                )
            )
            terminal: list[str] = []
            for start in range(0, len(lanes), _LANES_PER_QUERY):
                terminal.extend(
                    line
                    for line in rows.rows(
                        reader=settings.ledger_reader,
                        window_hours=settings.ledger_window_hours,
                        kinds=("TERMINAL",),
                        lanes=lanes[start : start + _LANES_PER_QUERY],
                    )
                    if "| TERMINAL |" in line
                )
        except LedgerReadError:
            return None
        return tuple(terminal), claims

    def records_due(
        self, folder_names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> frozenset[str]:
        """The folders whose job's newest TERMINAL row is older than the records age; none when it cannot be told."""
        if settings.records is None or not folder_names:
            return frozenset()
        found = self._job_rows(folder_names, settings)
        if found is None:
            return frozenset()
        terminal, claims = found
        open_names = self.ended_and_open_jobs((), claims)[1]
        newest: dict[str, datetime] = {}
        undated: set[str] = set()
        for line in terminal:
            lane = _LANE_CELL.search(line)
            if lane is None:
                continue
            stamp = _ROW_TIME.search(line)
            if stamp is None:
                undated.add(lane[1])
                continue
            at = datetime.fromisoformat(stamp[1])
            newest[lane[1]] = max(at, newest.get(lane[1], at))
        before = self.now() - timedelta(hours=settings.records.min_ended_hours)
        due: set[str] = set()
        for name in folder_names:
            job = self.job_of(name, settings.job_name_patterns) or name
            if job in open_names or name in open_names or job in undated:
                continue
            if job in newest and newest[job] < before:
                due.add(name)
        return frozenset(due)

    def record_files(
        self, folder: Path, settings: ModelJobReadingSettings
    ) -> tuple[Path, ...] | None:
        """Every plain file of a context folder that holds only records, else None.

        A repository, a link, a special file, a skipped folder or a held name keeps the folder, as does anything
        that could not be read inside the time allowed (OMN-28936).
        """
        if (
            settings.records is None
            or folder.is_symlink()
            or not folder.is_dir()
            or not any(
                folder.name.endswith(suffix) and len(folder.name) > len(suffix)
                for suffix in settings.companion_suffixes
            )
        ):
            return None
        held_name_patterns = settings.records.held_name_patterns
        skip_folder_names = settings.skip_folder_names
        deadline = self.monotonic() + settings.folder_scan_seconds
        monotonic = self.monotonic
        held = [re.compile(p, re.IGNORECASE) for p in held_name_patterns]
        unreadable: list[OSError] = []
        found: list[Path] = []
        for current, names, files in os.walk(folder, onerror=unreadable.append):
            if monotonic() >= deadline:
                return None
            bare = "HEAD" in files and {"objects", "refs"} <= set(names)
            if bare or ".git" in names or ".git" in files:
                return None
            if any(name in skip_folder_names for name in names):
                return None
            for name in (*names, *files):
                if any(p.fullmatch(name) for p in held):
                    return None
            for name in (*names, *files):
                path = Path(current, name)
                try:
                    mode = path.lstat().st_mode
                except OSError:
                    return None
                if stat.S_ISREG(mode):
                    found.append(path)
                elif not stat.S_ISDIR(mode):
                    return None
        return None if unreadable else tuple(sorted(found))

    def own_works(
        self, root: Path, names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> dict[str, bool | None]:
        """Each folder's own work.

        With records declared, a context folder holds none only when it holds no file at all, or only records that
        are due to be copied; anything else in it is not known, so it is kept.
        """
        works = {name: self.own_work(root / name, settings) for name in names}
        if settings.records is None:
            return works
        records: list[str] = []
        for name, work in works.items():
            if work is True or not any(
                name.endswith(suffix) for suffix in settings.companion_suffixes
            ):
                continue
            files = self.record_files(root / name, settings)
            if files is None or files:
                works[name] = None
            if files:
                records.append(name)
        for name in self.records_due(tuple(records), settings):
            works[name] = False
        return works

    def own_work(self, folder: Path, settings: ModelJobReadingSettings) -> bool | None:
        """Whether ``folder`` holds own work; None when it could not be fully checked inside the time allowed."""
        deadline = self.monotonic() + settings.folder_scan_seconds
        unreadable: list[OSError] = []
        repos: list[tuple[bool, int, int, int]] = []
        loose_files = False
        complete = True
        for current, names, files in os.walk(folder, onerror=unreadable.append):
            if self.monotonic() >= deadline:
                complete = False
                break
            if (
                files
                or any(Path(current, name).is_symlink() for name in names)
                or any(name in settings.skip_folder_names for name in names)
            ):
                loose_files = True
            bare = "HEAD" in files and {"objects", "refs"} <= set(names)
            if ".git" in names or ".git" in files or bare:
                repos.append(
                    self.read_repo_work(
                        Path(current), folder, settings.git_timeout_seconds
                    )
                )
            names[:] = [
                n
                for n in names
                if n != ".git" and n not in settings.skip_folder_names and not bare
            ]
        return self.own_work_verdict(
            complete and not unreadable, tuple(repos), loose_files
        )

    def process_references(self) -> ProtocolHeldPaths | None:
        """What the live processes hold now; None when it cannot be read."""
        return self.classes.process_references()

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
    ) -> tuple[tuple[ModelVolumeGrowth, ...], bool]:
        """The growth of each volume against the host's admission floor, read from a baseline at least min-span old.

        The reading file is overwritten on every tick, so the previous tick is often younger than the declared minimum
        span and would never make a rate. The history file beside it keeps the newest reading that is at least that old
        (and every newer one), so a short unit interval still measures a long fall (OMN-21663). A missing or damaged
        history means no growth yet. ``growth_paged`` is True when any volume reaches the floor within the horizon.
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
        floor_bytes = row.admission_floor_gb * 1024**3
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

    def _write(self, target: Path, reading: ModelLabDiskWatermarkReading) -> None:
        # The growth fields are the run's result and never part of the file: the file is the contract's own model.
        text = json.dumps(
            reading.model_dump(
                exclude={
                    "host_disk",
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
