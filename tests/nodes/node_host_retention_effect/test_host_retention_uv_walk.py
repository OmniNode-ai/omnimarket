# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The uv cache walk on a busy volume: a file that vanishes or cannot be read skips its entry, and an error names its cause.

On h105 the uv_cache class ended with three bare ``OSError`` lines: the pass kept only the exception type, so the cause (the
class budget spent by the size walk, a file that vanished under the walk, a permission or open-file limit) could not be read.
The walk now skips the entry a file of which cannot be read and keeps it (never evicts what it could not measure), and every
error line carries the exception's message.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    FilesystemUvArchive,
    ScanIncompleteError,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    _CLASS_BUDGET_SECONDS,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeUv,
    FakeUvArchive,
    make_ports,
)
from tests.nodes.node_host_retention_effect.test_host_retention_uv_cap import (
    _GIB,
    _run_uv,
    _uv_cache,
)

pytestmark = pytest.mark.unit


def _bucket(tmp_path: Path) -> Path:
    bucket = tmp_path / "archive-v0"
    for name in ("good", "bad"):
        (bucket / name).mkdir(parents=True)
        (bucket / name / "f").write_bytes(b"x" * 4096)
    return bucket


@pytest.mark.parametrize(
    "error", [FileNotFoundError(2, "vanished"), PermissionError(13, "denied")]
)
def test_a_file_that_vanishes_or_is_denied_skips_its_entry_and_the_walk_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    bucket = _bucket(tmp_path)
    real_lstat = os.lstat

    def lstat(path: str | os.PathLike[str]) -> os.stat_result:
        if str(path).endswith("/bad"):
            raise error
        return real_lstat(path)

    monkeypatch.setattr(os, "lstat", lstat)

    with pytest.raises(ScanIncompleteError) as raised:
        FilesystemUvArchive().scan(str(bucket), 1, 30.0)

    assert raised.value.filename.endswith("/bad"), (
        "the error names the entry it could not read"
    )
    assert [e.name for e in raised.value.entries] == ["good"], (
        "what was read before the failure is carried"
    )
    assert raised.value.entries[0].bytes == 4096, "control"


def test_an_error_line_names_the_exception_message(tmp_path: Path) -> None:
    path = tmp_path / "uv-cache"
    path.mkdir()
    ports = make_ports(
        uv=FakeUv(size=50 * _GIB, after=40 * _GIB),
        uv_archive=FakeUvArchive(fail_scan=True),
    )

    result = _run_uv(tmp_path, _uv_cache(path, cap_gib=30.0), ports=ports)

    assert any(
        e.endswith("uv-cache/archive-v0: OSError: scan refused") for e in result.errors
    ), result.errors
    assert result.error_details[0].path.endswith("uv-cache/archive-v0")


def test_the_uv_cache_budget_covers_a_593_s_size_walk_a_prune_and_a_second_walk() -> (
    None
):
    assert _CLASS_BUDGET_SECONDS["uv_cache"] >= 3 * 593
    assert sum(_CLASS_BUDGET_SECONDS.values()) < 3600
