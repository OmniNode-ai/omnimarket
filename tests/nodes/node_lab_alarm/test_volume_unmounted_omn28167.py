# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared data volume that is not mounted or cannot be read raises a lab alarm (OMN-28167).

An unmounted volume leaves its folder on the system disk: it lists, and its used share is the system disk's, so it
reads as healthy unless the mount table is compared with the mounts.
"""

from __future__ import annotations

import errno
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit

GIB = 1024**3


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


def _run(
    home: Path,
    volume: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mounts: str,
    fstab: str,
    unreadable: bool = False,
) -> list[str]:
    """One run of a host that declares ``volume``; the ledger rows it appended."""
    monkeypatch.setattr(
        handler_lab_disk_watermark, "_fstab", lambda: fstab, raising=False
    )
    overlay = home / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "pool-a",
                        "scheduler": "systemd-user",
                        "reading_file": "$HOME/pool-a.json",
                        "admission_floor_gb": 10,
                        "volumes": [
                            {"path": path, "warn_percent": 80, "page_percent": 85}
                            for path in ("/", str(volume))
                        ],
                    }
                ]
            }
        )
    )

    def usage(path: str) -> Usage:
        if unreadable and path == str(volume):
            raise OSError(errno.EIO, "Input/output error")
        return Usage(1000 * GIB, 100 * GIB, 900 * GIB)

    appender = _Appender()
    handler = HandlerLabDiskWatermark(
        usage=usage,
        now=lambda: datetime(2026, 12, 29, 11, 0, tzinfo=UTC),
        home=home,
        inodes=lambda _p: InodeUsage(100, 90),
        inode_appender=appender,
        cleanup_units=lambda: (),
        mounts=lambda: mounts,
    )
    request = ModelLabDiskWatermarkRequest(
        host_name="pool-a", overlay_file=str(overlay)
    )
    if unreadable:
        with pytest.raises(OSError, match="Input/output error"):
            handler.handle(request)
    else:
        handler.handle(request)
    return appender.rows


ROOT = "/dev/nvme0n1p2 / ext4 rw,relatime 0 0\n"


def _entry(point: Path, options: str = "defaults,nofail") -> str:
    return f"# data\nUUID=0000-1111 {point} ext4 {options} 0 2\n"


def test_a_declared_volume_in_the_mount_table_but_not_mounted_alarms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = tmp_path / "data"
    volume.mkdir()  # the empty folder the disk would be mounted on

    rows = _run(tmp_path, volume, monkeypatch, mounts=ROOT, fstab=_entry(volume))

    (row,) = rows
    assert f"{volume} on pool-a is not mounted" in row


def test_a_declared_volume_that_cannot_be_read_alarms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = tmp_path / "gone"

    rows = _run(tmp_path, volume, monkeypatch, mounts=ROOT, fstab="", unreadable=True)

    (row,) = rows
    assert f"{volume} on pool-a cannot be listed" in row


@pytest.mark.parametrize(
    ("mounted", "options"),
    [(True, "defaults"), (False, "defaults,noauto")],
)
def test_a_mounted_volume_or_one_not_meant_to_mount_is_quiet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mounted: bool,
    options: str,
) -> None:
    volume = tmp_path / "data"
    volume.mkdir()
    mounts = ROOT + (f"/dev/sda1 {volume} ext4 rw 0 0\n" if mounted else "")

    rows = _run(
        tmp_path, volume, monkeypatch, mounts=mounts, fstab=_entry(volume, options)
    )

    assert rows == []
