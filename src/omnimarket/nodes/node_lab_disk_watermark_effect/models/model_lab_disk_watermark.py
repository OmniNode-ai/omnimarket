# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Overlay, request and reading of the lab disk watermark (OMN-23384, OMN-23865)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from omnimarket.models.model_host_disk_orchestrator import (
    ModelHostDiskEvictRequested,
)
from omnimarket.models.model_host_disk_reading import (
    DiskClassName,
    ModelHostDiskRead,
    ModelHostDiskReadFailed,
)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Level = Literal["ok", "warn", "page"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelWatermarkVolume(_Frozen):
    path: NonEmptyStr
    warn_percent: int = Field(gt=0, le=100)
    page_percent: int = Field(gt=0, le=100)

    @model_validator(mode="after")
    def warn_is_below_page(self) -> Self:
        if self.warn_percent >= self.page_percent:
            raise ValueError("warn_percent must be below page_percent")
        return self


FilesystemClassName = Literal[
    "uv_cache", "worktrees", "lab_run", "lab_database", "temp", "user_cache"
]


class ModelClassRoot(_Frozen):
    """A directory whose children are one class's entries: the lane package cache, the worktrees, the lab-run folders.

    ``entries_subdir`` is the directory under ``path`` whose children are the entries (empty: the children of ``path``).
    """

    name: FilesystemClassName
    path: NonEmptyStr
    entries_subdir: str = ""


class ModelDockerReader(_Frozen):
    """The two commands that read docker, from the overlay; each prints one JSON object per line.

    ``df_command`` is ``docker system df --format '{{json .}}'`` (images, volumes, build cache) and ``exited_command`` is
    ``docker ps -a --filter status=exited --size --format '{{json .}}'``.
    """

    df_command: tuple[NonEmptyStr, ...] = Field(min_length=1)
    exited_command: tuple[NonEmptyStr, ...] = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelJobReadingSettings(_Frozen):
    """How the reader learns which jobs ended and which folders hold own work (OMN-28167)."""

    #: The folder classes whose folders are checked for own work.
    classes: tuple[DiskClassName, ...] = Field(min_length=1)
    #: Full-match patterns of a folder name whose ``job`` group is the owning job name.
    job_name_patterns: tuple[NonEmptyStr, ...] = Field(min_length=1)
    #: The reader name the ledger is asked under; it must be one the ledger reader answers.
    ledger_reader: NonEmptyStr
    ledger_window_hours: int = Field(gt=0)
    #: Past this time a folder counts as not checked, and is kept.
    folder_scan_seconds: int = Field(gt=0)
    git_timeout_seconds: int = Field(gt=0)
    #: The time one host's whole job reading may take, the ledger reads included (OMN-28934). Folders are checked
    #: largest first; one not reached in this time is kept, counted as unread and never a candidate.
    total_scan_seconds: int = Field(gt=0)
    #: The folders are split into this many slices by name and one pass checks one slice, so every folder is reached
    #: within that many passes instead of the largest being checked every time (OMN-28934).
    folder_slices: int = Field(default=1, gt=0)
    #: Folder names not searched for repositories.
    skip_folder_names: tuple[NonEmptyStr, ...] = ()
    companion_suffixes: tuple[NonEmptyStr, ...] = (".ctx",)
    #: Where another clone may borrow a folder's git objects (OMN-28934). Every alternates file under these and under the
    #: host's class roots is read before a folder with a git object store of its own is taken. None declared: no search
    #: is made, so every such folder is kept. A search that does not fit in one pass goes on in the next; it is complete
    #: once every place was read and every changed one read again, and until then every such folder is kept.
    borrower_search_roots: tuple[NonEmptyStr, ...] = ()
    #: The share of ``total_scan_seconds`` that is the search's own time: the folder checks end that much early, and the
    #: search has at least that long from its start, so it moves on in every pass however long the folders take.
    #: Not used when no search root is declared.
    borrower_search_share: float = Field(default=0.25, gt=0, lt=1)

    @model_validator(mode="after")
    def _patterns_name_a_job(self) -> ModelJobReadingSettings:
        for pattern in self.job_name_patterns:
            try:
                groups = re.compile(pattern).groupindex
            except re.error as exc:
                raise ValueError(
                    f"pattern {pattern!r} does not compile ({exc})"
                ) from None
            if "job" not in groups:
                raise ValueError(f"job name pattern {pattern!r} has no group named job")
        return self


class ModelBorrows(_Frozen):
    """What the alternates files under the searched roots name, and whether the search was complete (OMN-28934)."""

    #: (alternates file, objects directory it names), both real paths.
    borrows: tuple[tuple[str, str], ...]
    complete: bool


class ModelHostDiskEvictInput(_Frozen):
    """One evict command and what this host checks it against (OMN-28167)."""

    evict: ModelHostDiskEvictRequested
    host_name: NonEmptyStr
    #: The folder each class's entries lie in, from the host row of the reader's settings.
    roots: dict[DiskClassName, NonEmptyStr]
    job_reading: ModelJobReadingSettings
    #: Where one record per removal or would-removal is appended before it (OMN-28939). Unset: none is written.
    records_file: NonEmptyStr | None = None
    #: The host's reading file; the borrower search is saved beside it (OMN-28934). Unset: nothing is saved.
    reading_file: NonEmptyStr | None = None


class ModelHostDiskRemovalRecord(_Frozen):
    """One folder removed, or that would be removed in practice mode, written before the removal (OMN-28939)."""

    host_name: NonEmptyStr
    drive: NonEmptyStr
    class_name: DiskClassName
    path: NonEmptyStr
    bytes: int = Field(ge=0)
    reason: NonEmptyStr
    #: The job id read from the folder name; empty when the name carries none.
    owner: str
    practice_mode: bool
    recorded_at: datetime
    run_id: NonEmptyStr
    idempotency_key: NonEmptyStr


class ModelWatermarkHostEvict(_Frozen):
    """How this host serves the evict command (OMN-28939)."""

    #: The file removal records are appended to, as an absolute path.
    records_file: NonEmptyStr
    #: The host's practice switch: on, nothing is removed whatever a command says.
    practice: bool = True


class ModelHostDiskReadingSettings(_Frozen):
    """How a reading of consumers by class is taken and published: every value the reading needs beyond a host row."""

    tolerance_percent: float = Field(ge=0)
    bus_lane: NonEmptyStr
    read_topic: NonEmptyStr
    failed_topic: NonEmptyStr
    max_groups_per_class: int = Field(gt=0)
    interval_seconds: int = Field(gt=0)
    #: Absent: no job is reported ended and no folder is checked for own work, so the fill rule takes nothing.
    job_reading: ModelJobReadingSettings | None = None


class ModelWatermarkGrowth(_Frozen):
    page_hours_to_floor: float = Field(gt=0)
    min_span_minutes: int = Field(gt=0)


class ModelSuddenDrop(_Frozen):
    """A fall of free space of ``free_gb`` inside ``window_minutes`` raises an alarm (OMN-28171); both are settings."""

    free_gb: float = Field(gt=0)
    window_minutes: int = Field(gt=0)


class ModelVolumeGrowth(_Frozen):
    path: str
    free_gb_per_hour: float
    hours_to_floor: float | None
    span_minutes: float


class ModelDayVerdictSettings(_Frozen):
    """The host that judges every host's disk day (OMN-28174): whose days it reads, and the command that prints one."""

    hosts: tuple[NonEmptyStr, ...] = Field(min_length=1)
    #: Run without a shell; ``{host}`` and ``{file}`` are filled in. The judging host reads its own file directly.
    read_command: tuple[NonEmptyStr, ...] = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    ticket: NonEmptyStr


class ModelFailingVolume(_Frozen):
    path: NonEmptyStr
    reason: NonEmptyStr

    @model_validator(mode="after")
    def _reason_has_no_separator(self) -> Self:
        if "|" in self.reason or "\n" in self.reason or "\r" in self.reason:
            raise ValueError("reason must not contain '|' or a newline")
        return self


class ModelWatermarkHost(_Frozen):
    name: NonEmptyStr
    scheduler: Literal["systemd-user"]
    reading_file: NonEmptyStr
    #: The free space below which placement refuses a unit on this host (the placement contract's disk bar, or the
    #: host row's own ``min_free_disk_gb``). A page mark that leaves this much free or less would page after the
    #: admission floor has already refused, so the handler refuses such an overlay.
    admission_floor_gb: float = Field(gt=0)
    volumes: tuple[ModelWatermarkVolume, ...] = Field(min_length=1)
    #: Mounted drives with errors: named by an alarm, never read or cleaned (OMN-24239).
    failing_volumes: tuple[ModelFailingVolume, ...] = ()

    #: The class roots this host declares; a class with no root here is read as an unread class, never from a default.
    class_roots: tuple[ModelClassRoot, ...] = ()
    docker: ModelDockerReader | None = None
    growth: ModelWatermarkGrowth | None = None
    #: Unset: only the day-old baseline is compared.
    sudden_drop: ModelSuddenDrop | None = None
    #: Set on the one host that writes the lab's daily disk verdict.
    day_verdict: ModelDayVerdictSettings | None = None
    #: The machine's own host name, where it is not the row's name; the evict serve process finds its row by it.
    machine_name: NonEmptyStr | None = None
    #: Unset: the served evict command stays on practice and no removal record is written.
    evict: ModelWatermarkHostEvict | None = None

    @model_validator(mode="after")
    def _failing_not_watched(self) -> Self:
        watched = {volume.path for volume in self.volumes}
        overlap = watched & {volume.path for volume in self.failing_volumes}
        if overlap:
            raise ValueError(f"failing volume also watched: {sorted(overlap)}")
        return self


class ModelLabDiskWatermarkOverlay(_Frozen):
    hosts: tuple[ModelWatermarkHost, ...] = Field(min_length=1)
    #: Absent: the node only writes the reading file, as before OMN-23865.
    reading: ModelHostDiskReadingSettings | None = None


class ModelLabDiskWatermarkSchedule(_Frozen):
    """The timer's cadence and the bounds of one run. A run ends within its own interval: the class scan stops at its
    share of ``timeout_start_seconds`` and the unit's start timeout ends the run at ``timeout_start_seconds``, which sits
    below ``interval_seconds``, so a tick never overlaps the next. ``cpu_quota_percent`` is the unit's CPU ceiling in
    percent of one CPU."""

    first_pass: NonEmptyStr
    interval_seconds: int = Field(gt=0)
    accuracy: NonEmptyStr
    timeout_start_seconds: int = Field(gt=0)
    #: The share of ``timeout_start_seconds`` the class scan may spend. The docker reads (two commands, each bounded by the
    #: overlay's ``timeout_seconds``), the inode read and the publish run after it, so the share leaves room for them.
    scan_budget_percent: int = Field(gt=0, lt=100, default=70)
    cpu_quota_percent: int = Field(gt=0)
    description: NonEmptyStr

    @model_validator(mode="after")
    def _ends_within_its_interval(self) -> ModelLabDiskWatermarkSchedule:
        if not self.timeout_start_seconds < self.interval_seconds:
            raise ValueError(
                "a run must end within its interval: need timeout_start_seconds "
                f"({self.timeout_start_seconds}) < interval_seconds ({self.interval_seconds})"
            )
        return self


class ModelLabDiskWatermarkRequest(_Frozen):
    """Take one reading for ``host_name``; ``dry_run`` reads and reports and writes no file."""

    host_name: NonEmptyStr
    overlay_file: str = ""
    dry_run: bool = False
    #: Names the host disk event and its failure; a blank one is minted by the handler.
    correlation_id: str = ""
    #: Seconds the class scan may spend before it stops with the classes it has read (OMN-26097); None is unbounded.
    budget_seconds: float | None = Field(default=None, gt=0)


class ModelVolumeReading(_Frozen):
    path: str
    total_bytes: int
    free_bytes: int
    used_percent: float
    warn_percent: int
    page_percent: int
    level: Level


class ModelLabDiskWatermarkReading(_Frozen):
    """One reading; ``level`` is the worst of its volumes and ``paged`` is True at ``page``."""

    host_name: str
    read_at: str
    level: Level
    paged: bool
    volumes: tuple[ModelVolumeReading, ...]
    reading_file: str
    written: bool
    #: The host disk event this run published, or the typed failure; None when the overlay declares no ``reading``.
    #: Not part of the reading file: placement reads that file's ``level`` and nothing else changes in it.
    host_disk: ModelHostDiskRead | ModelHostDiskReadFailed | None = None


class ModelInodeAlarmDeclaration(_Frozen):
    """The inode alarm the contract declares: below which free share it fires, who owns it, and the ledger route it uses.

    The route is the one the lab stack reaper and the deploy agent use: a FRICTION row per alarm and one STATUS row with
    ``alarms=<n>``, appended through the bus append command whose environment variable this declaration names.
    """

    free_percent_below: float = Field(gt=0, lt=100)
    owner: NonEmptyStr
    lane: NonEmptyStr
    ticket: NonEmptyStr
    repeat_minutes: int = Field(gt=0)
    ledger_append_command_env: NonEmptyStr
    ledger_append_timeout_seconds: int = Field(gt=0)


class ModelDiskAlarmDeclaration(_Frozen):
    """The disk alarm the contract declares (OMN-28171): its horizon, its owner and the ledger route it uses."""

    #: The growth of a volume is read against a reading at least this old, so one busy hour is not a trend.
    min_span_minutes: int = Field(gt=0)
    #: A volume that reaches its page mark within these hours at that growth alarms before it is full.
    horizon_hours: float = Field(gt=0)
    #: A fault that clears and returns within these hours writes no second row; a sudden drop has no such hours.
    quiet_hours: float = Field(gt=0)
    owner: NonEmptyStr
    lane: NonEmptyStr
    ticket: NonEmptyStr
    ledger_append_command_env: NonEmptyStr
    ledger_append_timeout_seconds: int = Field(gt=0)
    #: The alert channel people read: how long one post may take, and how soon after its end a fault is posted again.
    post_timeout_seconds: float = Field(gt=0)
    post_quiet_minutes: float = Field(gt=0)


class ModelDiskAlarm(_Frozen):
    """One disk fault of this run and whether its ledger row was appended (OMN-28171)."""

    key: NonEmptyStr
    text: NonEmptyStr
    row: NonEmptyStr
    written: bool
    note: str = ""
    #: The alert channel took the message in this run (OMN-28174); a refused post is tried again on the next run.
    posted: bool = False


class ModelInodeReading(_Frozen):
    """The inode use of one declared volume; ``free_percent`` is the free inodes over all inodes."""

    path: str
    files: int
    free: int
    free_percent: float
    alarm: bool


class ModelInodeAlarm(_Frozen):
    """One volume read below the declared free share: the rows it writes, whether they were written, and why not."""

    host_name: str
    path: str
    free_percent: float
    free: int
    files: int
    threshold_percent: float
    owner: str
    rows: tuple[str, ...]
    written: bool
    note: str = ""


class ModelClassScanSkip(_Frozen):
    """The entries of one class the scan listed and then found gone (OMN-26097): skipped and counted, never raised."""

    class_name: NonEmptyStr
    skipped_entries: int = Field(ge=1)


class ModelDeadCleanupUnit(_Frozen):
    """A cleanup unit that is dead and every way it is (OMN-26097)."""

    unit: NonEmptyStr
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)


class ModelLabDiskWatermarkGrowthReading(ModelLabDiskWatermarkReading):
    """A reading with the growth of each volume against the admission floor (OMN-21663).

    The growth is a result of the run and never part of the ``host-disk-read`` event, so it sits beside the contract's
    output model and leaves that model, which the bus-model seam check pairs with the event's consumer, unchanged.
    """

    growth: tuple[ModelVolumeGrowth, ...] = ()
    growth_paged: bool = False
    #: Inode use per readable volume, the alarms below the declared free share, and the volumes whose inodes were unread
    #: (OMN-24562). Result only, like the growth: the reading file and the host disk event keep their shape.
    inodes: tuple[ModelInodeReading, ...] = ()
    inode_alarms: tuple[ModelInodeAlarm, ...] = ()
    inodes_unread: tuple[str, ...] = ()
    #: Entries a class scan listed and then found gone, per class (OMN-26097). Result only: the event keeps its shape.
    scan_skipped: tuple[ModelClassScanSkip, ...] = ()
    #: Every cleanup unit that is dead (OMN-26097) and the status line that names them. Result only, like the growth.
    dead_cleanup_units: tuple[ModelDeadCleanupUnit, ...] = ()
    cleanup_units_status: str = ""
    #: Every disk fault of the run and whether its ledger row was written (OMN-28171). Result only, like the growth.
    disk_alarms: tuple[ModelDiskAlarm, ...] = ()


class ModelLabDiskWatermarkScheduleResult(_Frozen):
    exit_code: int
    stdout: str = ""
    stderr: str = ""
