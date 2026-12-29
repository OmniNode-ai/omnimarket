# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared data volume that is not mounted or cannot be read raises a lab alarm (OMN-28167).

An unmounted volume leaves its folder on the system disk: it lists, and its used share is the system disk's, so it
reads as healthy unless the mount table is compared with the mounts.
"""

from __future__ import annotations

import errno
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.bus_binding.node_event_bus_overlay import (
    NODE_OVERLAYS_RELATIVE_PATH,
)
from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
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
# Taken at import, before any fixture replaces the reader. The merge base has no reader; an empty one stands in there, so
# the tests fail on the missing alarm and not at import.
REAL_FSTAB: Callable[[], str] = getattr(handler_lab_disk_watermark, "_fstab", str)


@pytest.fixture(autouse=True)
def _no_installer_declarations(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that declares no installer volume must not read the declarations of the host that runs it."""
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


class _Channel:
    def __init__(self) -> None:
        self.posts: list[str] = []

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        self.posts.append(text)
        return ModelAlarmSendReceipt(delivered=True, message_ref=str(len(self.posts)))


def _run(
    home: Path,
    volume: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mounts: str,
    fstab: str | None,
    unreadable: bool = False,
    channel: _Channel | None = None,
    dry_run: bool = False,
) -> list[str]:
    """One run of a host that declares ``volume``; the ledger rows it appended.

    ``fstab=None`` leaves the handler on its own reader of the file.
    """
    monkeypatch.setattr(
        handler_lab_disk_watermark,
        "_fstab",
        REAL_FSTAB if fstab is None else lambda: fstab,
        raising=False,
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
        open_channel=lambda _timeout: channel,
    )
    request = ModelLabDiskWatermarkRequest(
        host_name="pool-a", overlay_file=str(overlay), dry_run=dry_run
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


def test_a_volume_still_unmounted_is_posted_once_and_never_as_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = tmp_path / "data"
    volume.mkdir()
    channel = _Channel()

    for _ in range(3):
        _run(
            tmp_path,
            volume,
            monkeypatch,
            mounts=ROOT,
            fstab=_entry(volume),
            channel=channel,
        )

    (post,) = channel.posts
    assert f"{volume} on pool-a is not mounted" in post


def test_the_hosts_fstab_file_is_what_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = tmp_path / "data"
    volume.mkdir()
    real_read_text = Path.read_text
    present = [True]

    def read_text(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        if str(path) != "/etc/fstab":
            return real_read_text(path, encoding=encoding, errors=errors)
        if not present[0]:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        return _entry(volume)

    monkeypatch.setattr(Path, "read_text", read_text)

    (row,) = _run(tmp_path, volume, monkeypatch, mounts=ROOT, fstab=None)

    assert f"{volume} on pool-a is not mounted" in row
    present[0] = False
    assert REAL_FSTAB() == ""


def test_a_dry_run_sends_no_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = tmp_path / "data"
    volume.mkdir()
    channel = _Channel()

    rows = _run(
        tmp_path,
        volume,
        monkeypatch,
        mounts=ROOT,
        fstab=_entry(volume),
        channel=channel,
        dry_run=True,
    )

    assert rows == []
    assert channel.posts == []


def _declare(root: Path, *, mount_path: Path | str, bind_path: str) -> None:
    """The host installer's two declaration files under ``root``, each with one volume of pool-a."""
    folder = root / NODE_OVERLAYS_RELATIVE_PATH / "node_host_installer_effect"
    folder.mkdir(parents=True)
    (folder / "data-volumes.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": "data_volumes.v1",
                "mount_options": ["defaults", "nofail"],
                "hosts": {
                    "pool-a": {
                        "volumes": [{"label": "arc", "mount_path": str(mount_path)}]
                    }
                },
            }
        )
    )
    (folder / "ram-filesystem.yaml").write_text(
        yaml.safe_dump(
            {
                "schema": "ram_filesystem.v1",
                "hosts": {
                    "pool-a": {
                        "mounts": [
                            {
                                "name": "clones",
                                "path": bind_path,
                                "backing": "disk",
                                "source": "/mnt/second/clones",
                                "kind": "data",
                                "move_existing": True,
                            },
                            {"name": "scratch", "path": "/ram", "size_mib": 1},
                        ]
                    }
                },
            }
        )
    )


def test_a_declared_installer_volume_never_installed_alarms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No mount table line and no mount: the folder lies on the system disk and lists as healthy."""
    volume = tmp_path / "data"
    volume.mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    (tmp_path / "clones").mkdir()
    _declare(tmp_path / "cfg", mount_path=archive, bind_path="$HOME/clones")
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path / "cfg"))

    rows = _run(tmp_path, volume, monkeypatch, mounts=ROOT, fstab="")

    text = "\n".join(rows)
    assert f"{tmp_path / 'clones'} on pool-a is not mounted" in text
    assert f"{archive} on pool-a is not mounted" in text
    assert "/ram" not in text
    assert len(rows) == 2


def test_a_mounted_installer_volume_is_quiet_and_no_mounts_reading_judges_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume, archive, clones = (tmp_path / n for n in ("data", "archive", "clones"))
    for folder in (volume, archive, clones):
        folder.mkdir()
    _declare(tmp_path / "cfg", mount_path=f"{archive}/", bind_path="$HOME/clones")
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path / "cfg"))
    mounts = (
        ROOT
        + f"/dev/nvme0n1p2 {archive} ext4 rw 0 0\n"
        + f"/dev/nvme0n1p2 {clones} ext4 rw 0 0\n"
    )

    assert _run(tmp_path, volume, monkeypatch, mounts=mounts, fstab="") == []
    assert _run(tmp_path, volume, monkeypatch, mounts="", fstab="") == []


def test_a_mounted_installer_volume_that_cannot_be_read_alarms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bind of a device mounted elsewhere: only the declaration names its path."""
    volume, archive = tmp_path / "data", tmp_path / "archive"
    volume.mkdir()
    archive.mkdir()
    _declare(tmp_path / "cfg", mount_path=archive, bind_path=str(tmp_path / "gone"))
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path / "cfg"))
    mounts = (
        ROOT
        + f"/dev/nvme0n1p2 {archive} ext4 rw 0 0\n"
        + f"/dev/nvme0n1p2 {tmp_path / 'gone'} ext4 rw 0 0\n"
    )

    (row,) = _run(tmp_path, volume, monkeypatch, mounts=mounts, fstab="")

    assert f"{tmp_path / 'gone'} on pool-a cannot be listed" in row


@pytest.mark.parametrize("name", ["data-volumes.yaml", "ram-filesystem.yaml"])
@pytest.mark.parametrize(
    ("content", "error"),
    [
        (None, "FileNotFoundError"),
        ("hosts: [", "ParserError"),
        ("schema: another.v2\nhosts: {}\n", "ValidationError"),
    ],
)
def test_an_installer_declaration_that_cannot_be_read_alarms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: str | None,
    error: str,
) -> None:
    volume, archive, clones = (tmp_path / n for n in ("data", "archive", "clones"))
    for folder in (volume, archive, clones):
        folder.mkdir()
    _declare(tmp_path / "cfg", mount_path=archive, bind_path=str(clones))
    declared = next((tmp_path / "cfg").rglob(name))
    if content is None:
        declared.unlink()
    else:
        declared.write_text(content)
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path / "cfg"))

    text = "\n".join(_run(tmp_path, volume, monkeypatch, mounts=ROOT, fstab=""))

    assert f"{name} declares for pool-a cannot be read ({error})" in text
    # The other declaration is still judged.
    other = clones if name == "data-volumes.yaml" else archive
    assert f"{other} on pool-a is not mounted" in text
