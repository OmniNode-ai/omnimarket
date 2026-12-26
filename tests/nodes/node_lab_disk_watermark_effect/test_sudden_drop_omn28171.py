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

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 21, 11, 0, 0, tzinfo=UTC)
GIB = 1024**3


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
    """One pool host with one 1000 GiB volume, a reading every ten minutes."""

    def __init__(self, home: Path, **extra: object) -> None:
        self.home = home
        self.at = START
        self.used = 500
        self.appender = _Appender()
        self.overlay = home / "overlay.yaml"
        self.overlay.write_text(yaml.safe_dump({"hosts": [_row(**extra)]}))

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
