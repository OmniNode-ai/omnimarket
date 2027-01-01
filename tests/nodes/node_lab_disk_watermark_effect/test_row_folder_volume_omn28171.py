# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A volume's row names only the folder classes that lie on that volume (OMN-28171).

The recorded case: on 2026-12-29 the row for a lab host's system drive named a folder class that had grown by 58.5 GiB on
another drive of the host, while the only class of the alarmed drive had shrunk.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_host_disk_reading import (
    DiskClassName,
    ModelDiskClassReading,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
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
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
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


class _Classes(HostDiskClassReader):
    """The class scan of a made-up host: a test sets each class's size, None is a class that could not be read."""

    def __init__(self) -> None:
        super().__init__()
        self.sizes: dict[DiskClassName, int | None] = {}

    def read_classes(
        self, *_args: object, **_kwargs: object
    ) -> tuple[ModelDiskClassReading, ...]:
        return tuple(
            ModelDiskClassReading(
                class_name=name, status="unread", unread_reason="closed"
            )
            if size is None
            else ModelDiskClassReading(
                class_name=name, status="read", total_bytes=size * GIB
            )
            for name, size in self.sizes.items()
        )

    def skipped_by_class(self) -> tuple[tuple[str, int], ...]:
        return ()


class _Host:
    """Two volumes of 1000 GiB: ``temp`` lies on the first, ``worktrees`` and ``lab_run`` on the second."""

    def __init__(self, home: Path, *, sudden_drop: bool = False) -> None:
        self.home = home
        self.at = START
        self.first = home / "system"
        self.second = home / "data"
        for folder in (
            self.first / "temp",
            self.first / "srv",
            self.first / "opt",
            self.second / "worktrees",
            self.second / "lab-run",
        ):
            folder.mkdir(parents=True)
        self.used = {str(self.first): 500, str(self.second): 500}
        self.classes = _Classes()
        self.classes.sizes = {
            "temp": 40,
            "worktrees": 10,
            "lab_run": 10,
            "docker_images": 5,
        }
        self.appender = _Appender()
        host: dict[str, object] = {
            "name": "pool-a",
            "scheduler": "systemd-user",
            "reading_file": "$HOME/pool-a.json",
            "admission_floor_gb": 10,
            "volumes": [
                {"path": path, "warn_percent": 80, "page_percent": 85}
                for path in self.used
            ],
            "class_roots": [
                {"name": "temp", "path": str(self.first / "temp")},
                {"name": "worktrees", "path": str(self.second / "worktrees")},
                {"name": "lab_run", "path": str(self.second / "lab-run")},
            ],
        }
        if sudden_drop:
            host["sudden_drop"] = {"free_gb": 20, "window_minutes": 60}
        self.overlay = home / "overlay.yaml"
        self.overlay.write_text(
            yaml.safe_dump(
                {
                    "hosts": [host],
                    "reading": {
                        "tolerance_percent": 2,
                        "bus_lane": "dev",
                        "read_topic": "read",
                        "failed_topic": "failed",
                        "max_groups_per_class": 5,
                        "interval_seconds": 900,
                    },
                }
            )
        )

    def tick(self, *, hours: float, first: int = 500, second: int = 500) -> None:
        self.at += timedelta(hours=hours)
        self.used = {str(self.first): first, str(self.second): second}
        HandlerLabDiskWatermark(
            usage=lambda path: Usage(
                1000 * GIB, self.used[path] * GIB, (1000 - self.used[path]) * GIB
            ),
            now=lambda: self.at,
            home=self.home,
            inode_appender=self.appender,
            classes=self.classes,
            publisher=InMemoryHostDiskPublisher(),
        ).handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(self.overlay)
            )
        )

    def row(self, volume: Path) -> str:
        (row,) = [r for r in self.appender.rows if f"{volume} on pool-a" in r]
        return row


def _grown_on_the_second(host: _Host) -> None:
    """A day in which the second volume's worktrees grew and the first volume's one class shrank."""
    host.tick(hours=0)
    host.classes.sizes.update({"temp": 30, "worktrees": 68})
    host.tick(hours=25)


def test_names_the_folder_only_from_classes_of_the_alarmed_volume(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    _grown_on_the_second(host)
    host.tick(hours=1, first=870, second=870)

    first = host.row(host.first)
    assert "worktrees" not in first
    assert "lab_run" not in first
    assert "docker_images" not in first
    assert "no measured folder class grew" in first
    assert "folders of this volume not measured: opt, srv" in first
    assert "worktrees grew most, 58.0 GiB" in host.row(host.second)


def test_names_the_folder_of_a_class_that_grew_without_listing_folders(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.tick(hours=0)
    host.classes.sizes.update({"temp": 90})
    host.tick(hours=25)
    host.tick(hours=1, first=870)

    row = host.row(host.first)
    assert "temp grew most, 50.0 GiB" in row
    assert "folders of this volume" not in row


def test_names_the_folder_classes_not_measured_on_the_alarmed_volume_only(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.classes.sizes.update({"temp": None, "lab_run": None})
    host.tick(hours=0, first=870)

    row = host.row(host.first)
    assert "not measured: temp" in row
    assert "lab_run" not in row


def test_names_the_folder_of_the_alarmed_volume_on_a_sudden_drop(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path, sudden_drop=True)
    host.tick(hours=0)
    host.classes.sizes.update({"worktrees": 68})
    host.tick(hours=0.5, first=540)

    row = host.row(host.first)
    assert "lost 40 GiB" in row
    assert "worktrees" not in row
    assert "folders of this volume not measured: opt, srv" in row


def test_names_the_folder_of_no_class_that_is_mounted_from_another_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path)
    mounted = str(host.first / "temp")
    monkeypatch.setattr(
        handler_lab_disk_watermark,
        "_same_filesystem",
        lambda first, _second: first != mounted,
    )
    host.tick(hours=0)
    host.classes.sizes.update({"temp": 90})
    host.tick(hours=25)
    host.tick(hours=1, first=870)

    row = host.row(host.first)
    assert "temp grew" not in row
    assert "no measured folder class grew" in row
