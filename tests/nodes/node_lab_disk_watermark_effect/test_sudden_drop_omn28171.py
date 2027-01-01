# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fall of free space inside the hour, and the folder classes it moves in (OMN-28171).

The recorded case: on 2026-12-26 a pool host's root volume lost 35 GiB inside an hour and got it back. The alarm
compared one baseline a day old, and sized neither the database folders, the temp folder nor the user caches, so no
program named what grew.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_host_disk_reading import ALL_CLASSES
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    disk_alarm,
    handler_lab_disk_watermark,
    host_disk_classes,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    InMemoryHostDiskPublisher,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models import (
    model_lab_disk_watermark as models,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskReadingSettings,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
    ModelVolumeReading,
    ModelWatermarkHost,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 21, 11, 0, 0, tzinfo=UTC)
GIB = 1024**3
MIB = 1024**2
_ADDED = ("lab_database", "temp", "user_cache")


@pytest.fixture(autouse=True)
def _folders_lie_on_the_made_up_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up volume is ``/``; where the run's temp folder is another disk, its folders must still count as on it."""
    monkeypatch.setattr(
        handler_lab_disk_watermark, "_same_filesystem", lambda *_paths: True
    )


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


def _row(**extra: object) -> dict[str, object]:
    return {
        "name": "pool-a",
        "scheduler": "systemd-user",
        "reading_file": "$HOME/pool-a.json",
        "admission_floor_gb": 10,
        "volumes": [{"path": "/", "warn_percent": 80, "page_percent": 85}],
        **extra,
    }


class _Host:
    """One pool host with one 1000 GiB volume, a reading every ten minutes.

    With ``scan`` the overlay declares ``reading``, so each run also sizes the declared folder classes.
    """

    def __init__(self, home: Path, *, scan: bool = False, **extra: object) -> None:
        self.home = home
        self.at = START
        self.used = 500
        self.appender = _Appender()
        self.overlay = home / "overlay.yaml"
        document: dict[str, object] = {"hosts": [_row(**extra)]}
        if scan:
            document["reading"] = _SETTINGS.model_dump(mode="json")
        self.overlay.write_text(yaml.safe_dump(document))

    def tick(self, used: int) -> ModelLabDiskWatermarkGrowthReading:
        self.at += timedelta(minutes=10)
        self.used = used
        return HandlerLabDiskWatermark(
            usage=lambda _p: Usage(
                1000 * GIB, self.used * GIB, (1000 - self.used) * GIB
            ),
            now=lambda: self.at,
            home=self.home,
            inodes=lambda _p: InodeUsage(100, 90),
            inode_appender=self.appender,
            cleanup_units=lambda: (),
            classes=HostDiskClassReader(process_references=lambda: None),
            publisher=InMemoryHostDiskPublisher(),
        ).handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(self.overlay)
            )
        )


_DROP = {"sudden_drop": {"free_gb": 30, "window_minutes": 60}}


def test_a_fall_past_the_declared_size_inside_the_window_alarms_once(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path, **_DROP)
    for used in (500, 505, 515):
        assert host.tick(used).disk_alarms == ()
    (alarm,) = host.tick(535).disk_alarms
    assert alarm.key == "drop:/"
    assert "lost 35 GiB in 30 minutes" in alarm.text
    host.tick(536)
    assert len(host.appender.rows) == 1


def test_the_same_fall_spread_over_more_than_the_window_is_quiet(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path, **_DROP)
    for step in range(30):
        assert host.tick(500 + 3 * step // 2).disk_alarms == ()


def test_no_declared_size_no_alarm(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.tick(500)
    assert host.tick(600).disk_alarms == ()


_SETTINGS = ModelHostDiskReadingSettings(
    tolerance_percent=5,
    bus_lane="dev",
    read_topic="onex.evt.omnimarket.host-disk-read.v1",
    failed_topic="onex.evt.omnimarket.host-disk-read-failed.v1",
    max_groups_per_class=10,
    interval_seconds=300,
)


def _read(roots: list[dict[str, str]]) -> dict[str, object]:
    reader = HostDiskClassReader(process_references=lambda: None)
    row = ModelWatermarkHost.model_validate(_row(class_roots=roots))
    return {c.class_name: c for c in reader.read_classes(row, _SETTINGS)}


def test_temp_counts_its_files_and_folders(tmp_path: Path) -> None:
    root = tmp_path / "tmp"
    (root / "run-1").mkdir(parents=True)
    (root / "run-1" / "a").write_bytes(b"x" * 8192)
    (root / "lane.log").write_bytes(b"x" * 8192)
    reading = _read([{"name": "temp", "path": str(root)}])["temp"]
    assert reading.status == "read"
    assert reading.entry_count == 2
    assert {g.package for g in reading.groups} == {"run-1", "lane.log"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_database_folder_this_user_cannot_read_is_unread_not_small(
    tmp_path: Path,
) -> None:
    closed = tmp_path / "data" / "postgres-data"
    closed.mkdir(parents=True)
    (closed / "base").write_bytes(b"x" * 8192)
    closed.chmod(0)
    try:
        reading = _read([{"name": "lab_database", "path": str(tmp_path / "data")}])[
            "lab_database"
        ]
    finally:
        closed.chmod(0o700)
    assert reading.status == "unread"
    assert "1 of 1 entries not readable" in reading.unread_reason


def test_an_undeclared_added_class_is_not_reported() -> None:
    assert tuple(_read([])) == ALL_CLASSES


def _fill(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("name", _ADDED)
def test_a_subfolder_this_user_cannot_read_makes_the_class_unread_not_small(
    tmp_path: Path, name: str
) -> None:
    closed = tmp_path / "data" / "entry" / "closed"
    _fill(closed / "big", 50 * MIB)
    closed.chmod(0)
    try:
        reading = _read([{"name": name, "path": str(tmp_path / "data")}])[name]
    finally:
        closed.chmod(0o700)
    assert reading.status == "unread"
    assert "1 of 1 entries not readable" in reading.unread_reason


@pytest.mark.parametrize("name", _ADDED)
def test_a_folder_this_user_can_read_is_sized_with_its_loose_files(
    tmp_path: Path, name: str
) -> None:
    root = tmp_path / "data"
    _fill(root / "entry" / "nested" / "big", 2 * MIB)
    _fill(root / "loose", 2 * MIB)
    reading = _read([{"name": name, "path": str(root)}])[name]
    assert reading.status == "read"
    assert reading.total_bytes >= 4 * MIB
    assert {g.package for g in reading.groups} == {"entry", "loose"}


@pytest.mark.parametrize("name", _ADDED)
def test_an_added_class_that_grew_deep_inside_since_the_last_run_is_not_read_small(
    tmp_path: Path, name: str
) -> None:
    deep = tmp_path / "data" / "run-1" / "a" / "b"
    _fill(deep / "small", 4096)
    row = ModelWatermarkHost.model_validate(
        _row(class_roots=[{"name": name, "path": str(tmp_path / "data")}])
    )
    # Process references that read, and hold nothing: the condition under which a walk may be kept for the next run.
    reader = HostDiskClassReader(process_references=ProcessReferences)

    def class_bytes() -> int:
        classes = reader.read_classes(
            row, _SETTINGS, entry_cache_file=tmp_path / "walks.json"
        )
        return next(c.total_bytes for c in classes if c.class_name == name)

    assert class_bytes() < 2 * MIB
    _fill(deep / "big", 2 * MIB)
    assert class_bytes() >= 2 * MIB


def test_the_row_names_the_folder_class_that_grew_since_the_high_point(
    tmp_path: Path,
) -> None:
    cache, temp = tmp_path / "cache", tmp_path / "tmp"
    _fill(cache / "uv" / "a", 4096)
    _fill(temp / "run-1" / "a", 4096)
    host = _Host(
        tmp_path,
        scan=True,
        class_roots=[
            {"name": "temp", "path": str(temp)},
            {"name": "user_cache", "path": str(cache)},
        ],
        **_DROP,
    )
    host.tick(500)
    # More growth than the fall's, but before the high point: a baseline older than that point names the wrong class.
    _fill(cache / "uv" / "b", 4 * MIB)
    host.tick(500)
    host.tick(500)
    # Grown a run before the alarm: the newest earlier scan as a baseline would see nothing grow.
    _fill(temp / "run-1" / "b", 2 * MIB)
    assert host.tick(515).disk_alarms == ()
    (alarm,) = host.tick(535).disk_alarms
    assert alarm.key == "drop:/"
    assert "since then temp grew most" in alarm.text
    (row,) = host.appender.rows
    assert "since then temp grew most" in row


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_the_row_says_an_added_class_with_a_closed_subfolder_was_not_measured(
    tmp_path: Path,
) -> None:
    closed = tmp_path / "data" / "entry" / "closed"
    _fill(closed / "big", 2 * MIB)
    _fill(tmp_path / "tmp" / "run-1" / "a", 4096)
    host = _Host(
        tmp_path,
        scan=True,
        class_roots=[
            {"name": "lab_database", "path": str(tmp_path / "data")},
            {"name": "temp", "path": str(tmp_path / "tmp")},
        ],
        **_DROP,
    )
    closed.chmod(0)
    try:
        host.tick(500)
        (alarm,) = host.tick(535).disk_alarms
    finally:
        closed.chmod(0o700)
    not_measured = alarm.text.split("not measured: ")[1].split(";")[0].split(", ")
    assert "lab_database" in not_measured
    assert "temp" not in not_measured


def test_a_fall_of_exactly_the_declared_size_alarms(tmp_path: Path) -> None:
    host = _Host(tmp_path, **_DROP)
    host.tick(500)
    (alarm,) = host.tick(530).disk_alarms
    assert "lost 30 GiB" in alarm.text


def test_a_high_point_exactly_one_window_old_still_counts(tmp_path: Path) -> None:
    host = _Host(tmp_path, **_DROP)
    for used in (500, 510, 510, 510, 510, 510):
        assert host.tick(used).disk_alarms == ()
    (alarm,) = host.tick(535).disk_alarms
    assert "lost 35 GiB in 60 minutes" in alarm.text


def _volume(path: str, free_gib: int) -> ModelVolumeReading:
    return ModelVolumeReading(
        path=path,
        total_bytes=1000 * GIB,
        free_bytes=free_gib * GIB,
        used_percent=50.0,
        warn_percent=80,
        page_percent=85,
        level="ok",
    )


def _drops(
    volumes: list[ModelVolumeReading],
    history: list[tuple[datetime, dict[str, int]]],
    folders: list[tuple[datetime, dict[str, int]]] | None = None,
    sizes: dict[str, int] | None = None,
) -> list[disk_alarm.DiskFault]:
    return disk_alarm.drop_faults(
        "pool-a",
        volumes,
        history,
        folders or [],
        sizes or {},
        (),
        START + timedelta(minutes=30),
        models.ModelSuddenDrop(free_gb=30, window_minutes=60),
    )


@pytest.mark.parametrize(
    "first_history",
    [{"/a": 500 * GIB}, {}],
    ids=["first-volume-quiet", "first-volume-without-history"],
)
def test_a_fall_on_the_second_volume_alarms(first_history: dict[str, int]) -> None:
    history = [(START, {**first_history, "/b": 500 * GIB})]
    faults = _drops([_volume("/a", 500), _volume("/b", 465)], history)
    assert [fault.key for fault in faults] == ["drop:/b"]


def test_the_scan_taken_at_the_high_point_is_the_baseline() -> None:
    at_high = START + timedelta(minutes=10)
    (fault,) = _drops(
        [_volume("/", 465)],
        [(at_high, {"/": 500 * GIB})],
        folders=[
            (START, {"temp": 0, "user_cache": 0}),
            (at_high, {"temp": 0, "user_cache": 10 * GIB}),
        ],
        sizes={"temp": 2 * GIB, "user_cache": 10 * GIB},
    )
    assert "since then temp grew most" in fault.text


def test_with_no_scan_up_to_the_high_point_the_oldest_scan_is_the_baseline() -> None:
    (fault,) = _drops(
        [_volume("/", 465)],
        [(START, {"/": 500 * GIB})],
        folders=[
            (START + timedelta(minutes=10), {"temp": 0}),
            (START + timedelta(minutes=20), {"temp": 2 * GIB}),
        ],
        sizes={"temp": 2 * GIB},
    )
    assert "since then temp grew most" in fault.text


def test_a_class_unread_at_the_high_point_is_not_named_as_grown(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    _fill(tmp_path / "tmp" / "run-1" / "a", 4096)
    host = _Host(
        tmp_path,
        scan=True,
        class_roots=[
            {"name": "lab_database", "path": str(data)},
            {"name": "temp", "path": str(tmp_path / "tmp")},
        ],
        **_DROP,
    )
    host.tick(500)
    # Readable only now: its size at the high point is unknown, not zero.
    _fill(data / "entry" / "big", 2 * MIB)
    (alarm,) = host.tick(535).disk_alarms
    assert "lab_database grew" not in alarm.text


def test_an_added_class_above_the_volume_used_bytes_does_not_refuse_the_reading(
    tmp_path: Path,
) -> None:
    """The added folders can hold one another or another class (a user cache holds the uv cache): no volume sum."""
    _fill(tmp_path / "cache" / "uv" / "a", 4096)
    host = _Host(
        tmp_path,
        scan=True,
        volumes=[{"path": str(tmp_path), "warn_percent": 80, "page_percent": 85}],
        class_roots=[{"name": "user_cache", "path": str(tmp_path / "cache")}],
    )
    reading = host.tick(0).host_disk
    assert reading is not None
    assert "user_cache" in {
        c.class_name for c in getattr(reading, "classes", ()) if c.status == "read"
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_subfolder_listed_but_not_searchable_makes_the_class_unread(
    tmp_path: Path,
) -> None:
    closed = tmp_path / "data" / "entry" / "closed"
    _fill(closed / "big", 2 * MIB)
    closed.chmod(0o400)
    try:
        reading = _read([{"name": "temp", "path": str(tmp_path / "data")}])["temp"]
    finally:
        closed.chmod(0o700)
    assert reading.status == "unread"


@pytest.mark.parametrize("call", ["lstat", "scandir"])
def test_a_path_that_vanishes_inside_an_entry_leaves_the_class_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    _fill(tmp_path / "data" / "entry" / "gone" / "a", 4096)
    real = getattr(os, call)

    def vanished(path: str, *args: object, **kwargs: object) -> object:
        if str(path).endswith(os.sep + "gone"):
            raise FileNotFoundError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(host_disk_classes.os, call, vanished)
    reading = _read([{"name": "temp", "path": str(tmp_path / "data")}])["temp"]
    assert reading.status == "read"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_one_closed_entry_of_three_makes_the_class_unread(tmp_path: Path) -> None:
    for name in ("a", "b"):
        _fill(tmp_path / "data" / name / "f", 4096)
    closed = tmp_path / "data" / "c"
    _fill(closed / "f", 4096)
    closed.chmod(0)
    try:
        reading = _read([{"name": "temp", "path": str(tmp_path / "data")}])["temp"]
    finally:
        closed.chmod(0o700)
    assert reading.status == "unread"
    assert "1 of 3 entries not readable" in reading.unread_reason


@pytest.mark.parametrize("name", _ADDED)
def test_an_added_class_stops_at_the_scan_budget(tmp_path: Path, name: str) -> None:
    _fill(tmp_path / "data" / "entry" / "a", 4096)
    row = ModelWatermarkHost.model_validate(
        _row(class_roots=[{"name": name, "path": str(tmp_path / "data")}])
    )
    reader = HostDiskClassReader(process_references=lambda: None)
    classes = reader.read_classes(row, _SETTINGS, budget_seconds=0)
    reading = next(c for c in classes if c.class_name == name)
    assert reading.status == "unread"
    assert "scan budget spent" in reading.unread_reason
