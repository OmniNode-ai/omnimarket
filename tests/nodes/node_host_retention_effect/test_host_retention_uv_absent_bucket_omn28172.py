# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared uv cache bucket folder that does not exist yields no entry and is reported absent, not an error.

Every case runs a real folder tree through the real archive port; only the uv binary and the disk reading are fakes.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    FilesystemUvArchive,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionResult,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeDisk,
    FakeUv,
    entry,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit

_GIB = 2**30
_BUCKETS = ["archive-v0", "git-v0/checkouts"]


def _cache(tmp_path: Path) -> Path:
    """A cache with one old unpacked wheel and no git checkouts bucket."""
    path = tmp_path / "uv-cache"
    entry(path / "archive-v0", "wheel-old", days=40)
    return path


def _spec(path: Path, rule: str) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "path": str(path),
        "uv_binary": "uv",
        "ci_prune": False,
        "timeout_seconds": 1800,
    }
    if rule == "cap":
        spec["min_gib"] = 1.0
        spec["cap"] = {"cap_gib": 1.0, "buckets": _BUCKETS, "keep_days": 7.0}
    else:
        spec["free_disk"] = {
            "min_free_gib": 50.0,
            "target_free_gib": 60.0,
            "buckets": _BUCKETS,
            "keep_days": 7.0,
        }
    return spec


def _run(
    tmp_path: Path, path: Path, rule: str, *, dry_run: bool = False
) -> ModelHostRetentionResult:
    ports = replace(
        make_ports(
            uv=FakeUv(size=50 * _GIB, after=50 * _GIB), disk=FakeDisk(free=3 * _GIB)
        ),
        uv_archive=FilesystemUvArchive(),
    )
    return run(
        tmp_path, {"uv_caches": [_spec(path, rule)]}, ports=ports, dry_run=dry_run
    )


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("rule", ["cap", "free_disk"])
def test_absent_uv_bucket_is_reported_absent_and_fails_nothing(
    tmp_path: Path, rule: str, dry_run: bool
) -> None:
    path = _cache(tmp_path)
    missing = str(path / "git-v0" / "checkouts")

    result = _run(tmp_path, path, rule, dry_run=dry_run)

    assert result.errors == ()
    assert result.error_details == ()
    assert result.status == "ok"
    assert result.absent == (missing,)
    assert not [i for i in result.items if i.path.startswith(missing)]
    assert not [k for k in result.kept if k.path.startswith(missing)]
    # The bucket that does exist is still worked on.
    assert [Path(i.path).name for i in result.items if i.action == "evict"] == [
        "wheel-old"
    ]
    assert (path / "archive-v0" / "wheel-old").exists() is dry_run


@pytest.mark.parametrize("rule", ["cap", "free_disk"])
def test_absent_uv_bucket_control_unreadable_bucket_stays_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rule: str
) -> None:
    path = _cache(tmp_path)
    denied = path / "git-v0" / "checkouts"
    denied.mkdir(parents=True)
    real_scandir = os.scandir

    def scandir(target: Any) -> Any:
        if str(target) == str(denied):
            raise PermissionError(13, "Permission denied", str(target))
        return real_scandir(target)

    monkeypatch.setattr(os, "scandir", scandir)

    result = _run(tmp_path, path, rule)

    assert result.absent == ()
    assert len(result.errors) == 1
    assert "PermissionError" in result.errors[0]
    assert str(denied) in result.errors[0]


def test_absent_uv_bucket_control_a_file_in_the_bucket_place_stays_an_error(
    tmp_path: Path,
) -> None:
    path = _cache(tmp_path)
    (path / "git-v0").mkdir()
    (path / "git-v0" / "checkouts").write_text("not a folder")

    result = _run(tmp_path, path, "cap")

    assert result.absent == ()
    assert len(result.errors) == 1
    assert "NotADirectoryError" in result.errors[0]
