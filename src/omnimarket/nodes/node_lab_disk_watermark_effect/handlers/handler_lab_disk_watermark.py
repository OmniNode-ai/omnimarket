# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read each declared volume against its marks, write the reading file, report the worst level."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
import zlib
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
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
from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.models.model_host_disk_reading import (
    FILESYSTEM_CLASSES,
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
    CATEGORY,
    DiskFault,
    _write_atomic,
    alarm_row,
    baseline_of,
    drop_faults,
    grower,
    load_disk_alarm,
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
    HistoryEntry,
    dump_history,
    load_history,
    volume_growth,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    ProtocolHostDiskPublisher,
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
    ModelBorrows,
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
    ModelAppendOutcome,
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


def _floor_faults(
    row: ModelWatermarkHost,
    reading: ModelLabDiskWatermarkGrowthReading,
    named: set[str],
) -> list[DiskFault]:
    """A growth page is a fault of its own unless the volume is already named, so it is told like the others."""
    if row.growth is None:
        return []
    return [
        DiskFault(
            f"floor:{volume.path}",
            f"{volume.path} on {row.name} reaches the {row.admission_floor_gb:g} GB admission floor in "
            f"{volume.hours_to_floor:.1f} hours",
        )
        for volume in reading.growth
        if volume.hours_to_floor is not None
        and volume.hours_to_floor <= row.growth.page_hours_to_floor
        and volume.path not in named
    ]


_POSTED, _ENDED = "posted ", "ended "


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
    still_open: frozenset[str] = frozenset(),
) -> tuple[ModelDiskAlarm, ...]:
    """One alarm per fault; its row is appended once, and again only after the fault has cleared and the quiet hours have passed.

    A drop is an event and has no quiet hours: once it is neither a fault nor in ``still_open``, the next one alarms.

    The alert channel gets one post when a fault begins and one when it ends. A row or a post that did not go out is
    not remembered, so the next tick tries again, and the alarm says why.

    ``judged`` is the key prefix ``faults`` is complete for: a remembered fault outside it is neither over nor forgotten.
    Empty means every fault of the host."""
    stamp = now.strftime(STAMP_FORMAT)
    known = _load_state(state_file)
    present = {fault.key for fault in faults} | still_open
    quiet = timedelta(hours=declaration.quiet_hours)
    # A fault that comes and goes around its limit (a volume at 84.9 and 85.1 percent) stays one row for the quiet hours.
    state = {
        key: at
        for key, at in known.items()
        if not _fault_key(key).startswith(judged)
        or key.startswith(_POSTED)
        or key in present
        or (not key.startswith("drop:") and now - _parse(at, now) < quiet)
    }
    posts: dict[str, ModelAlarmSendReceipt] = {}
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
        # Send every page directly before the first ledger append can wait on its queue.
        for fault in faults:
            if _POSTED + fault.key in state:
                continue
            ended_at = state.get(_ENDED + fault.key)
            if ended_at is not None and now - _parse(ended_at, now) < timedelta(
                minutes=declaration.post_quiet_minutes
            ):
                continue
            receipt = channel.send(
                category=CATEGORY,
                text=f":rotating_light: Lab disks: {fault.text}. Owner: {declaration.owner}.",
            )
            posts[fault.key] = receipt
            if receipt.delivered:
                state[_POSTED + fault.key] = stamp
        # If the unit ends inside the append, the next tick retries only the row.
        if state != known:
            _write_atomic(state_file, json.dumps(state, sort_keys=True) + "\n")
            known = state.copy()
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
        post = posts.get(fault.key)
        if post is not None and not post.delivered:
            note = f"{note}; not posted: {post.failure}".lstrip("; ")
        alarms.append(
            ModelDiskAlarm(
                key=fault.key,
                text=fault.text,
                row=row,
                written=written,
                note=note,
                posted=post is not None and post.delivered,
                delivered=persist
                and (fault.key in state or _POSTED + fault.key in state),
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


class _CaughtAppender:
    """An append that raises is a refused append: the run goes on and the alarm's note names the cause (OMN-28167)."""

    def __init__(self, inner: ProtocolReadingAppender) -> None:
        self.inner = inner

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        try:
            return self.inner.append(rows, request_id)
        except (OSError, subprocess.SubprocessError) as exc:
            return ModelAppendOutcome(status="error", message=str(exc)[:2000])


def _caught(appender: ProtocolReadingAppender | None) -> _CaughtAppender | None:
    return None if appender is None else _CaughtAppender(appender)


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

    @staticmethod
    def _with_untold(
        reading: ModelLabDiskWatermarkGrowthReading, *, live: bool
    ) -> ModelLabDiskWatermarkGrowthReading:
        """A fault that was told is not a failure of this reading; one that reached nobody is (OMN-28167).

        ``live`` is False for a dry run and for a local check with no alarm route: nothing was to be sent.
        """
        if not live:
            return reading
        told = {a.key for a in reading.disk_alarms if a.delivered}
        untold = [
            *(a.key for a in reading.disk_alarms if not a.delivered),
            # an inode alarm is told when its rows went out now or inside the repeat interval
            *(
                f"inode:{a.path}"
                for a in reading.inode_alarms
                if not (a.written or a.note.startswith("already alarmed"))
            ),
            *(
                f"cleanup:{d.unit}"
                for d in reading.dead_cleanup_units
                if f"cleanup:{d.unit}" not in told
            ),
        ]
        return reading.model_copy(update={"untold_keys": tuple(dict.fromkeys(untold))})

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
            appender=_caught(
                self.inode_appender
                or build_appender(declaration, row.name, self.environ)
            ),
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
        route = self._alarm_route(
            row, scheduled=not request.overlay_file and not request.dry_run
        )
        live = not request.dry_run and (
            route.channel is not None or route.appender is not None
        )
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
            return self._with_untold(
                reading.model_copy(
                    update={
                        "disk_alarms": self._disk_alarms(
                            row, reading, None, reading_file, not request.dry_run, route
                        )
                    }
                ),
                live=live,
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
            borrower_search_file=None
            if request.dry_run
            else self.borrower_search_file(str(reading_file)),
        )
        return self._with_untold(
            reading.model_copy(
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
            ),
            live=live,
        )

    def _alarm_route(self, row: ModelWatermarkHost, *, scheduled: bool) -> _AlarmRoute:
        """The ledger appender and the alert channel of this run's alarms and day verdict."""
        declared = load_disk_alarm()
        appender = self.inode_appender or build_appender(
            declared, row.name, self.environ
        )
        # The service reads the host overlay. Its direct page must work even without a ledger route.
        # An explicit overlay with no ledger is a local check and stays off the live channel.
        channel = (
            self.open_channel(declared.post_timeout_seconds)
            if scheduled or appender is not None
            else None
        )
        return _AlarmRoute(declared, _caught(appender), channel)

    def _disk_alarms(
        self,
        row: ModelWatermarkHost,
        reading: ModelLabDiskWatermarkGrowthReading,
        host_disk: ModelHostDiskRead | ModelHostDiskReadFailed | None,
        reading_file: Path,
        persist: bool,
        route: _AlarmRoute,
    ) -> tuple[ModelDiskAlarm, ...]:
        """One ledger message per fault of this run: a full volume, a volume about to be full, a dead cleanup unit (OMN-28171)."""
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
        marked = volume_faults(
            row.name,
            reading.volumes,
            baseline_of(volumes, now, span),
            now,
            declared.horizon_hours,
            grower(baseline_of(folders, now, span), sizes, unread),
        )
        faults = [
            *marked,
            *_floor_faults(row, reading, {f.key.partition(":")[2] for f in marked}),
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
        # A fall wavering around its declared size is one drop: it is over once less than half of that size is still
        # lost inside the window, so the same reading at half the size says which drops are open.
        drop = row.sudden_drop
        half = drop and drop.model_copy(update={"free_gb": drop.free_gb / 2})
        still_open = frozenset(
            fault.key
            for fault in drop_faults(
                row.name, reading.volumes, volumes, (), {}, (), now, half
            )
        )
        if persist:
            free = {volume.path: volume.free_bytes for volume in reading.volumes}
            self._remember(volume_file, volumes, now, free, span)
            if sizes:
                self._remember(class_file, folders, now, sizes, span)
        return raise_disk_alarms(
            row.name,
            faults,
            declared,
            now=now,
            appender=route.appender,
            state_file=reading_file.with_name(f"{reading_file.name}.disk-alarm.json"),
            persist=persist,
            channel=route.channel,
            still_open=still_open,
        )

    def _remember(
        self,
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
            e
            for e in entries
            if e[0] <= now and (baseline is None or e[0] >= baseline[0])
        ]
        self._write_text(
            path, dump_history([*kept, (now, dict(values))][-HISTORY_LIMIT:])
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
        borrower_search_file: Path | None = None,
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
        jobs_unread = False
        if settings.job_reading is not None:
            classes, ended, open_jobs, jobs_unread = self._read_jobs(
                row,
                settings.job_reading,
                classes,
                interval_seconds=settings.interval_seconds,
                borrower_search_file=borrower_search_file,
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
            jobs_unread=jobs_unread,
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
        *,
        interval_seconds: int,
        borrower_search_file: Path | None = None,
    ) -> tuple[
        tuple[ModelDiskClassReading, ...], tuple[str, ...], tuple[str, ...], bool
    ]:
        """The classes with each unheld folder's own work filled in, and the ended and open jobs.

        An unread ledger reports no job ended and leaves every folder unchecked, so the fill rule takes nothing.
        """
        deadline = self.monotonic() + settings.total_scan_seconds
        # The folder checks end early enough to leave the borrower search its share of the time (OMN-28934).
        folder_deadline = deadline
        if settings.borrower_search_roots:
            folder_deadline -= (
                settings.total_scan_seconds * settings.borrower_search_share
            )
        roots: dict[str, Path] = {
            root.name: Path(root.path) / (root.entries_subdir or "")
            for root in row.class_roots
        }
        checked_classes = tuple(
            reading
            for reading in classes
            if reading.class_name in settings.classes and reading.status == "read"
        )
        names = tuple(
            group.package for reading in checked_classes for group in reading.groups
        )
        found = self.jobs(names, settings)
        if found is None:
            return classes, (), (), True
        # One pass checks one slice of the folders; the reading interval turns the slice.
        slot = int(self.now().timestamp() // interval_seconds) % settings.folder_slices
        # One order over every class, so the total time goes to the folders that hold the most first.
        order = sorted(
            (-group.bytes, reading.class_name, group.package, group.revision)
            for reading in checked_classes
            for group in reading.groups
            if not group.held_copies
        )
        verdicts: dict[tuple[str, str, str], dict[str, bool | None]] = {}
        stores: dict[tuple[str, str, str], list[Path]] = {}
        # A folder nobody read may borrow its objects from a store that was read (git alternates), so one such folder
        # changes what every other store is judged by (OMN-28825).
        passed: list[bool] = [
            True
            for reading in classes
            if reading.class_name in settings.classes
            and (
                reading.status != "read"
                or reading.groups_omitted
                or any(group.held_copies for group in reading.groups)
            )
        ]
        for _, class_name, package, revision in order:
            own: bool | None = None
            cut: list[bool] = []
            in_slice = zlib.crc32(package.encode()) % settings.folder_slices == slot
            if in_slice and self.monotonic() < folder_deadline:
                own = self.own_work(
                    roots[class_name] / package,
                    settings,
                    total_deadline=folder_deadline,
                    on_cut=partial(cut.append, True),
                    on_unread=partial(passed.append, True),
                    stores=stores.setdefault((class_name, package, revision), []),
                )
            else:
                cut.append(True)
                passed.append(True)
            verdicts[(class_name, package, revision)] = {
                "own_work": own,
                "scan_unreached": bool(cut),
            }
        kept: dict[str, int] = {}
        # A folder another clone borrows from is kept and counted; one whose borrowers are not known is kept. The
        # search comes after the folders and has its own time, so every pass takes it further, also after folder
        # checks that ran past their end.
        search_deadline = max(
            deadline,
            self.monotonic()
            + settings.total_scan_seconds * settings.borrower_search_share,
        )
        borrows = self.read_borrows(
            tuple(roots.values()),
            settings,
            deadline=search_deadline,
            state_file=borrower_search_file,
        )
        for key, verdict in verdicts.items():
            if verdict["own_work"] is not False or not stores.get(key):
                continue
            owning, folder_name, _ = key
            borrowed = self.borrowed(roots[owning] / folder_name, borrows, stores[key])
            if borrowed is not False:
                kept[owning] = kept.get(owning, 0) + 1
                verdict["own_work"] = True if borrowed else None
        if passed:
            for key, verdict in verdicts.items():
                if verdict["own_work"] is not False:
                    continue
                owning, folder_name, _ = key
                local = tuple(
                    self.holds_local_objects(
                        store,
                        roots[owning] / folder_name,
                        settings.git_timeout_seconds,
                        time_left=lambda: deadline - self.monotonic(),
                    )
                    for store in stores[key]
                )
                found_local = sum(1 for answer in local if answer is not False)
                if found_local:
                    kept[owning] = kept.get(owning, 0) + found_local
                    verdict["own_work"] = True if True in local else None
        checked = []
        for reading in classes:
            if reading in checked_classes:
                groups = tuple(
                    group.model_copy(
                        update=verdicts.get(
                            (reading.class_name, group.package, group.revision), {}
                        )
                    )
                    for group in reading.groups
                )
                reading = reading.model_copy(
                    update={
                        "groups": groups,
                        "unread_folders": sum(g.scan_unreached for g in groups),
                        "kept_object_stores": kept.get(reading.class_name, 0),
                    }
                )
            checked.append(reading)
        return tuple(checked), found[0], found[1], False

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
        repository: Path,
        folder: Path,
        timeout: float,
        *,
        time_left: Callable[[], float] = lambda: math.inf,
    ) -> tuple[bool, int, int, int]:
        """(readable, changed, untracked, unpushed) of one repository found under ``folder``.

        Every ref counts when the git directory goes away with the folder; a linked work tree of a clone that stays
        counts only the commits of its own HEAD.
        """

        def ask(*args: str) -> str:
            left = time_left()
            if left <= 0:
                raise subprocess.TimeoutExpired(("git", *args), 0.0)
            return HandlerLabDiskWatermark._git(repository, min(timeout, left), *args)

        try:
            common = Path(
                ask(
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                )
            ).resolve()
            changed = untracked = 0
            if ask("rev-parse", "--is-bare-repository") != "true":
                lines = ask(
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
                ask("rev-parse", "--verify", "--quiet", "HEAD")
                revisions.append("HEAD")
            except subprocess.CalledProcessError:
                pass
            unpushed = (
                int(
                    ask(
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
    def holds_local_objects(
        repository: Path,
        folder: Path,
        timeout: float,
        *,
        time_left: Callable[[], float] = lambda: math.inf,
    ) -> bool | None:
        """Whether a store that goes away with ``folder`` holds an object no remote ref reaches; None when unread.

        Every object in the store counts, one no ref names included: another folder may borrow it (OMN-28825).
        """

        def ask(*args: str) -> str:
            left = time_left()
            if left <= 0:
                raise subprocess.TimeoutExpired(("git", *args), 0.0)
            return HandlerLabDiskWatermark._git(repository, min(timeout, left), *args)

        try:
            common = Path(
                ask("rev-parse", "--path-format=absolute", "--git-common-dir")
            ).resolve()
            if not common.is_relative_to(folder.resolve()):
                return False
            held = ask(
                "cat-file", "--batch-all-objects", "--batch-check=%(objectname)"
            ).split()
            reached = ask("rev-list", "--objects", "--no-object-names", "--remotes")
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        return not set(held) <= set(reached.split())

    def borrower_search_file(self, reading_file: str) -> Path:
        """The borrower search is saved beside the host's reading file (OMN-28934)."""
        target = expand(reading_file, self.home)
        return target.with_name(f"{target.name}.borrower-search.sqlite")

    def read_borrows(
        self,
        class_roots: tuple[Path, ...],
        settings: ModelJobReadingSettings,
        *,
        deadline: float | None = None,
        state_file: Path | None = None,
    ) -> ModelBorrows:
        """Every objects directory an alternates file names, under the class roots and the declared search roots.

        A place is one folder under a root. A pass reads as many unread places as its time allows and saves each in
        ``state_file`` with its stamp, the time it was read and its alternates lines, so a later pass goes on where this
        one stopped. Once no place is unread, every saved place is compared with its stamp and each changed one is read
        again. ``complete`` is True only for a pass that ends all of that inside its time; without a declared search
        root it is never True, and a clone may then be borrowed by one that was not seen (OMN-28934).
        """
        if not settings.borrower_search_roots:
            return ModelBorrows(borrows=(), complete=False)
        if deadline is None:
            deadline = self.monotonic() + settings.total_scan_seconds
        declared = (*class_roots, *map(Path, settings.borrower_search_roots))
        real = {root.resolve() for root in declared}
        roots = sorted(r for r in real if not real & set(r.parents))
        skip = frozenset(settings.skip_folder_names)
        if state_file is not None:
            try:
                state_file.parent.mkdir(parents=True, exist_ok=True)
                return self._search(str(state_file), roots, skip, deadline)
            except (sqlite3.OperationalError, OSError):
                pass  # locked, full or unwritable: the saved search is left as it is
            except sqlite3.DatabaseError:
                # Not a database any more: it is dropped, and the next pass starts over.
                state_file.unlink(missing_ok=True)
        return self._search(":memory:", roots, skip, deadline)

    def _search(
        self,
        database: str,
        roots: Sequence[Path],
        skip: frozenset[str],
        deadline: float,
    ) -> ModelBorrows:
        """One pass over the search saved in ``database``. Every statement commits on its own."""
        scope = json.dumps([[str(root) for root in roots], sorted(skip)])
        with closing(sqlite3.connect(database, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS scope (value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS places (path BLOB PRIMARY KEY, stamp TEXT, read_at TEXT,"
                " borrows TEXT, partial INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS unread ON places (path) WHERE stamp IS NULL"
            )
            if db.execute("SELECT value FROM scope").fetchone() != (scope,):
                db.execute("DELETE FROM scope")
                db.execute("DELETE FROM places")
                db.execute("INSERT INTO scope VALUES (?)", (scope,))
            db.executemany(
                "INSERT OR IGNORE INTO places (path) VALUES (?)",
                [(os.fsencode(root),) for root in roots],
            )
            complete = self._read_unread(db, skip, deadline)
            if complete:
                complete = self._mark_changed(db, deadline) and self._read_unread(
                    db, skip, deadline
                )
            if complete:
                partial_place = db.execute(
                    "SELECT 1 FROM places WHERE partial LIMIT 1"
                ).fetchone()
                complete = partial_place is None
            borrows = tuple(
                (source, target)
                for (text,) in db.execute(
                    "SELECT borrows FROM places WHERE borrows IS NOT NULL"
                )
                for source, target in json.loads(text)
            )
        return ModelBorrows(borrows=borrows, complete=complete)

    def _read_unread(
        self, db: sqlite3.Connection, skip: frozenset[str], deadline: float
    ) -> bool:
        """Read unread places until none is left (True) or the time is up."""
        while True:
            row = db.execute(
                "SELECT path FROM places WHERE stamp IS NULL LIMIT 1"
            ).fetchone()
            if row is None:
                return True
            if self.monotonic() >= deadline:
                return False
            self._read_place(db, os.fsdecode(row[0]), skip)

    def _mark_changed(self, db: sqlite3.Connection, deadline: float) -> bool:
        """Mark every changed place unread; False when the time was up before all were compared."""
        changed: list[tuple[int]] = []
        compared = True
        for rowid, raw, stamp in db.execute("SELECT rowid, path, stamp FROM places"):
            if self.monotonic() >= deadline:
                compared = False
                break
            if stamp != self._place_stamp(os.fsdecode(raw))[0]:
                changed.append((rowid,))
        db.executemany("UPDATE places SET stamp = NULL WHERE rowid = ?", changed)
        return compared

    @staticmethod
    def _place_stamp(path: str) -> tuple[str, int]:
        """The stamp of a place and its latest change time; an unreadable part stamps its error.

        It holds the inode, change time and size of the folder and, where there is an objects folder, of ``objects``,
        ``objects/info`` and the alternates file.
        """
        parts: list[str] = []
        latest = 0
        for part in ("", "objects", "objects/info", "objects/info/alternates"):
            try:
                found = os.stat(os.path.join(path, part) if part else path)
            except (FileNotFoundError, NotADirectoryError):
                parts.append("-")
                if part == "objects":
                    break
                continue
            except OSError as exc:
                parts.append(type(exc).__name__)
                continue
            latest = max(latest, found.st_ctime_ns)
            parts.append(f"{found.st_ino}.{found.st_ctime_ns}.{found.st_size}")
        return "|".join(parts), latest

    def _read_place(
        self, db: sqlite3.Connection, path: str, skip: frozenset[str]
    ) -> None:
        """Read one place: queue the folders in it that are not yet known and save its alternates lines."""
        read_at = datetime.now(UTC)
        # The stamp is taken before the reading, so a change during the reading is seen by the next comparison.
        stamp, latest = self._place_stamp(path)
        partial = False
        borrows: list[tuple[str, str]] = []
        folders: list[str] = []
        has_objects = has_head = False
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    is_folder = entry.is_dir()
                    has_objects = has_objects or (is_folder and entry.name == "objects")
                    has_head = has_head or (not is_folder and entry.name == "HEAD")
                    if is_folder and not entry.is_symlink():
                        folders.append(entry.name)
        except (FileNotFoundError, NotADirectoryError):
            db.execute("DELETE FROM places WHERE path = ?", (os.fsencode(path),))
            return
        except OSError:
            partial = True
        if has_objects:
            objects = Path(path, "objects")
            alternates = objects / "info" / "alternates"
            try:
                for line in os.fsdecode(alternates.read_bytes()).splitlines():
                    if not line or line.startswith("#"):
                        continue
                    # A quoted path is not decoded here, so the search does not count as complete.
                    partial = partial or line.startswith('"')
                    borrows.append(
                        (str(alternates.resolve()), str((objects / line).resolve()))
                    )
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                partial = True
        db.executemany(
            "INSERT OR IGNORE INTO places (path) VALUES (?)",
            [
                (os.fsencode(os.path.join(path, name)),)
                for name in folders
                if name not in skip and not (name == "objects" and has_head)
            ],
        )
        # A place that could not be read whole, or that changed within a second of its reading (the filesystem clock
        # is coarse), never compares equal again.
        recent = latest >= int((read_at.timestamp() - 1) * 1e9)
        db.execute(
            "UPDATE places SET stamp = ?, read_at = ?, borrows = ?, partial = ? WHERE path = ?",
            (
                f"again:{stamp}" if partial or recent else stamp,
                read_at.isoformat(),
                json.dumps(borrows) if borrows else None,
                int(partial),
                os.fsencode(path),
            ),
        )

    def borrowed(
        self,
        folder: Path,
        borrows: ModelBorrows,
        stores: Sequence[Path] | None = None,
    ) -> bool | None:
        """Whether a clone outside ``folder`` names an objects directory inside it; None when that is not known.

        It is not known when the search was not complete and ``folder`` holds a git object store of its own.
        ``stores`` are the repositories already found under ``folder``; None walks it for them.
        """
        real = folder.resolve()
        if any(
            Path(target).is_relative_to(real) and not Path(source).is_relative_to(real)
            for source, target in borrows.borrows
        ):
            return True
        if borrows.complete:
            return False
        if stores is None:
            stores = []
            unreadable: list[OSError] = []
            for current, names, files in os.walk(real, onerror=unreadable.append):
                if ".git" in names or ("HEAD" in files and "objects" in names):
                    stores.append(Path(current))
            if unreadable:
                return None
        owned = any(
            (store / "objects").is_dir() or (store / ".git" / "objects").is_dir()
            for store in stores
        )
        return None if owned else False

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
                for line in rows.rows(
                    reader=settings.ledger_reader,
                    window_hours=settings.ledger_window_hours,
                    kinds=("TERMINAL",),
                    lanes=lanes[start : start + _LANES_PER_QUERY],
                ):
                    found = _LANE_CELL.search(line)
                    if found is not None and "| TERMINAL |" in line:
                        terminal.append(found[1])
        except LedgerReadError:
            return None
        return self.ended_and_open_jobs(tuple(terminal), claims)

    def own_work(
        self,
        folder: Path,
        settings: ModelJobReadingSettings,
        *,
        total_deadline: float = math.inf,
        on_cut: Callable[[], None] = lambda: None,
        on_unread: Callable[[], None] = lambda: None,
        stores: list[Path] | None = None,
    ) -> bool | None:
        """Whether ``folder`` holds own work; None when it could not be fully checked inside the time allowed.

        ``total_deadline`` is the monotonic time the whole job reading ends at; no git question runs past it.
        """
        deadline = min(self.monotonic() + settings.folder_scan_seconds, total_deadline)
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
                if stores is not None:
                    stores.append(Path(current))
                repos.append(
                    self.read_repo_work(
                        Path(current),
                        folder,
                        settings.git_timeout_seconds,
                        time_left=lambda: total_deadline - self.monotonic(),
                    )
                )
            names[:] = [
                n
                for n in names
                if n != ".git" and n not in settings.skip_folder_names and not bare
            ]
        verdict = self.own_work_verdict(
            complete and not unreadable, tuple(repos), loose_files
        )
        if not complete or unreadable or not all(repo[0] for repo in repos):
            on_unread()
        if verdict is None and self.monotonic() >= total_deadline:
            on_cut()
        return verdict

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
                    "untold_keys",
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
