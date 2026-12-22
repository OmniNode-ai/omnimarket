# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published snapshot is readable by a reader that is not the writer's account (OMN-28003).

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


def test_a_published_file_is_world_readable_under_a_private_umask(
    tmp_path: Path,
) -> None:
    previous = os.umask(0o077)
    try:
        _write_atomic(tmp_path / "linear-2026-12-22.json", "{}")
    finally:
        os.umask(previous)
    mode = stat.S_IMODE((tmp_path / "linear-2026-12-22.json").stat().st_mode)
    assert mode == 0o644
