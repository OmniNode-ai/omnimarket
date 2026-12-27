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
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskReadingSettings,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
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


def test_a_temp_folder_that_grew_deep_inside_since_the_last_run_is_not_read_small(
    tmp_path: Path,
) -> None:
    deep = tmp_path / "tmp" / "run-1" / "a" / "b"
    _fill(deep / "small", 4096)
    row = ModelWatermarkHost.model_validate(
        _row(class_roots=[{"name": "temp", "path": str(tmp_path / "tmp")}])
    )
    # Process references that read, and hold nothing: the condition under which a walk may be kept for the next run.
    reader = HostDiskClassReader(process_references=ProcessReferences)

    def temp_bytes() -> int:
        classes = reader.read_classes(
            row, _SETTINGS, entry_cache_file=tmp_path / "walks.json"
        )
        return next(c.total_bytes for c in classes if c.class_name == "temp")

    assert temp_bytes() < 2 * MIB
    _fill(deep / "big", 2 * MIB)
    assert temp_bytes() >= 2 * MIB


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
    not_measured = alarm.text.split("not measured: ")[1].split(", ")
    assert "lab_database" in not_measured
    assert "temp" not in not_measured
