# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared or mounted volume that is read-only or cannot be listed is a fault (OMN-28167).

A dead disk keeps its mount and its cached free space, so the used share alone reads it as healthy.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    access_faults,
    list_volume,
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
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import GIB, NOW, make_host, overlay_document, write_overlay

pytestmark = pytest.mark.unit

MOUNTS = (
    "/dev/nvme0n1p2 / ext4 rw,relatime 0 0\n"
    "/dev/sda1 /ext ext4 rw,relatime,emergency_ro 0 0\n"
    "/dev/sdb1 /old ext4 ro 0 0\n"
    "tmpfs /run tmpfs ro 0 0\n"
)


def _listing(dead: dict[str, OSError]) -> Callable[[str], None]:
    def listing(path: str) -> None:
        if path in dead:
            raise dead[path]

    return listing


def test_read_only_and_unlistable_volumes_are_faults() -> None:
    dead: dict[str, OSError] = {"/ext": OSError(errno.EIO, "Input/output error")}

    faults = access_faults("lab-a", MOUNTS, ["/"], _listing(dead))

    assert [(f.key, f.text) for f in faults] == [
        (
            "access:/ext",
            "/ext on lab-a is mounted read-only and cannot be listed (Input/output error)",
        ),
        ("access:/old", "/old on lab-a is mounted read-only"),
    ]


def test_a_declared_folder_that_is_gone_is_a_fault() -> None:
    gone: dict[str, OSError] = {
        "/data": FileNotFoundError(errno.ENOENT, "No such file or directory")
    }

    faults = access_faults("lab-a", "", ["/data"], _listing(gone))

    assert [f.key for f in faults] == ["access:/data"]


def test_a_folder_this_user_may_not_read_is_not_judged() -> None:
    closed: dict[str, OSError] = {
        "/data": PermissionError(errno.EACCES, "Permission denied")
    }

    assert access_faults("lab-a", "", ["/data"], _listing(closed)) == []


ROOT_ONLY = "/dev/nvme0n1p2 / ext4 rw 0 0\n"


def test_a_commented_or_incomplete_fstab_line_names_no_volume() -> None:
    fstab = (
        "#UUID=0000-1111 /retired ext4 defaults 0 2\n"
        "# /old was on /dev/sdb1 during installation\n"
        "\n"
        "UUID=0000-2222 /short ext4\n"
    )

    assert access_faults("lab-a", ROOT_ONLY, [], _listing({}), fstab) == []


def test_a_swap_line_in_fstab_names_no_volume() -> None:
    fstab = "UUID=0000-1111 none swap sw 0 0\n/swap.img none swap sw 0 0\n"

    assert access_faults("lab-a", ROOT_ONLY, [], _listing({}), fstab) == []


def test_an_unmounted_volume_that_no_setting_declares_is_a_fault() -> None:
    fstab = "UUID=0000-1111 /data ext4 defaults 0 2\n"

    faults = access_faults("lab-a", ROOT_ONLY, ["/"], _listing({}), fstab)

    assert [(f.key, f.text) for f in faults] == [
        ("access:/data", "/data on lab-a is not mounted")
    ]
    assert access_faults("lab-a", "", [], _listing({}), fstab) == []


def test_a_trailing_slash_in_an_fstab_mount_point_is_the_same_volume() -> None:
    mounts = ROOT_ONLY + "/dev/sda1 /data ext4 rw 0 0\n"
    fstab = (
        "UUID=0000-1111 /data/ ext4 defaults 0 2\nUUID=0000-2222 / ext4 defaults 0 1\n"
    )

    assert access_faults("lab-a", mounts, ["/data"], _listing({}), fstab) == []


def test_only_data_filesystems_on_a_device_are_listed_from_the_mounts() -> None:
    mounts = ROOT_ONLY + (
        "/dev/loop0 /snap/core squashfs ro 0 0\nsystemd-1 /srv ext4 ro 0 0\n"
    )

    assert access_faults("lab-a", mounts, [], _listing({})) == []


def test_a_device_mounted_twice_is_judged_at_its_shortest_mount_point() -> None:
    mounts = ROOT_ONLY + (
        "/dev/sda1 /data ext4 rw 0 0\n/dev/sda1 /var/lib/pods/data ext4 ro 0 0\n"
    )

    assert access_faults("lab-a", mounts, [], _listing({})) == []


def test_a_declared_folder_takes_the_options_of_the_mount_holding_it() -> None:
    faults = access_faults("lab-a", MOUNTS, ["/old/sub"], _listing({}))

    assert "/old/sub on lab-a is mounted read-only" in [f.text for f in faults]


def test_an_unmounted_volume_is_not_also_called_read_only() -> None:
    mounts = "/dev/nvme0n1p2 / ext4 ro 0 0\n"
    fstab = "UUID=0000-1111 /data ext4 defaults 0 2\n"

    faults = access_faults("lab-a", mounts, [], _listing({}), fstab)

    assert [f.text for f in faults] == [
        "/ on lab-a is mounted read-only",
        "/data on lab-a is not mounted",
    ]


def test_an_error_on_reading_the_first_entry_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Dead:
        def __enter__(self) -> Iterator[None]:
            def entries() -> Iterator[None]:
                raise OSError(errno.EIO, "Input/output error")
                yield None

            return entries()

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(os, "scandir", lambda _path: _Dead())

    with pytest.raises(OSError, match="Input/output error"):
        list_volume("/data")


class _Appender:
    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        return ModelAppendOutcome(status="accepted", message=request_id)


class _Channel:
    def __init__(self) -> None:
        self.posts: list[str] = []

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        self.posts.append(text)
        return ModelAlarmSendReceipt(delivered=True, message_ref=str(len(self.posts)))


def _tick(
    tmp_path: Path,
    overlay: Path,
    channel: _Channel,
    *,
    mounts: str = "",
    fstab: str = "",
    dead: tuple[tuple[str, tuple[str, ...]], ...] = (),
) -> ModelLabDiskWatermarkGrowthReading:
    handler = HandlerLabDiskWatermark(
        usage=lambda _path: Usage(100 * GIB, 10 * GIB, 90 * GIB),
        now=lambda: NOW,
        home=tmp_path,
        classes=HostDiskClassReader(
            now=NOW.timestamp,
            process_references=lambda: ProcessReferences(
                directories=[], blobs=[], commands=[]
            ),
        ),
        publisher=InMemoryHostDiskPublisher(),
        inode_appender=_Appender(),
        cleanup_units=lambda: dead,
        open_channel=lambda _timeout: channel,
        mounts=lambda: mounts,
        fstab=lambda: fstab,
    )
    return handler.handle(
        ModelLabDiskWatermarkRequest(host_name="pool-a", overlay_file=str(overlay))
    )


@pytest.mark.parametrize("scan_declared", [True, False])
def test_the_run_reports_the_row_and_post_that_went_out_before_the_readings(
    tmp_path: Path, scan_declared: bool
) -> None:
    overlay = write_overlay(
        tmp_path,
        overlay_document(make_host(tmp_path), docker=False, reading=scan_declared),
    )

    result = _tick(
        tmp_path,
        overlay,
        _Channel(),
        mounts=ROOT_ONLY,
        fstab="UUID=0000-1111 /data ext4 defaults 0 2\n",
    )

    (alarm,) = [a for a in result.disk_alarms if a.key == "access:/data"]
    assert (alarm.written, alarm.posted) == (True, True)


def test_the_volume_check_leaves_another_fault_of_the_host_alone(
    tmp_path: Path,
) -> None:
    overlay = write_overlay(
        tmp_path, overlay_document(make_host(tmp_path), docker=False, reading=False)
    )
    channel = _Channel()
    dead = (("cleanup.timer", ("failed",)),)

    for _ in range(2):
        _tick(tmp_path, overlay, channel, dead=dead)

    (post,) = channel.posts
    assert "cleanup.timer" in post
