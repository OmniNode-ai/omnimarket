# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published snapshot is readable by whoever its directory admits, not only by the writer (OMN-28003).

The lab fill pod reads the hourly linear-<date>.json through a read-only mount as another user.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_linear_snapshot_effect.handlers.handler_linear_snapshot import (
    _write_atomic,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("directory_umask", "published"), [(0o022, 0o644), (0o027, 0o640), (0o077, 0o600)]
)
def test_a_published_file_takes_its_directory_read_bits_under_a_private_umask(
    tmp_path: Path, directory_umask: int, published: int
) -> None:
    directory = tmp_path / "plans-today"
    previous = os.umask(directory_umask)
    try:
        directory.mkdir()
        os.umask(0o077)
        _write_atomic(directory / "linear-2026-12-22.json", "{}")
    finally:
        os.umask(previous)
    mode = stat.S_IMODE((directory / "linear-2026-12-22.json").stat().st_mode)
    assert mode == published
