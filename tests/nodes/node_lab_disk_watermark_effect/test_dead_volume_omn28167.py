# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared or mounted volume that is read-only or cannot be listed is a fault (OMN-28167).

A dead disk keeps its mount and its cached free space, so the used share alone reads it as healthy.
"""

from __future__ import annotations

import errno
from collections.abc import Callable

import pytest

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    access_faults,
)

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
