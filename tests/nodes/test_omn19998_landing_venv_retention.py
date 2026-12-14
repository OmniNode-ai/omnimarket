# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998 -- retention class landing-venvs: aged landing-* folders under ~/.cache."""

from __future__ import annotations

import datetime as dt
import errno
import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_cache_tree_retention as mod,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_cache_tree_retention import (
    NodeCacheTreeRetention,
    load_cache_tree_policy,
)
from omnimarket.nodes.node_retention_cleanup.models.model_cache_tree_retention import (
    CacheTreeEntry,
    CacheTreeRequest,
)

NOW = dt.datetime(2026, 12, 1, 0, 0, tzinfo=dt.UTC)


def _folder(root: Path, name: str, days: float) -> Path:
    path = root / name / "lib" / "mod.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    stamp = (NOW - dt.timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))
    return root / name


def _declared() -> CacheTreeEntry:
    return next(
        e for e in load_cache_tree_policy().entries if e.name == "landing-venvs"
    )


def _run(
    entry: CacheTreeEntry, root: Path, *, dry_run: bool
) -> mod.CacheTreeItemResult:
    moved = entry.model_copy(update={"path": str(root)})
    result = NodeCacheTreeRetention().handle(
        CacheTreeRequest(entries=[moved], now=NOW, dry_run=dry_run)
    )
    assert len(result.items) == 1
    return result.items[0]


def test_contract_declares_the_landing_venvs_class() -> None:
    entry = _declared()
    assert entry.path == "~/.cache"
    assert entry.pattern == "landing-*"
    assert entry.keep_days == 14
    assert entry.enabled


def test_dry_run_removes_nothing_and_reads_the_aged_folder_as_eligible(
    tmp_path: Path,
) -> None:
    aged = _folder(tmp_path, "landing-aged", 30)
    res = _run(_declared(), tmp_path, dry_run=True)
    assert res.status == "dry_run"
    assert (res.units_eligible, res.units_removed) == (1, 0)
    assert aged.exists()


def test_pass_removes_only_the_aged_landing_folder(tmp_path: Path) -> None:
    aged = _folder(tmp_path, "landing-aged", 30)
    recent = _folder(tmp_path, "landing-recent", 1)
    other = _folder(tmp_path, "other-aged", 30)
    res = _run(_declared(), tmp_path, dry_run=False)
    assert res.status == "ok"
    assert res.units_removed == 1
    assert not aged.exists()
    assert recent.exists()
    assert other.exists()


def test_failed_removal_records_the_errno(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aged = _folder(tmp_path, "landing-aged", 30)

    def refuse(path: Path) -> None:
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(mod.shutil, "rmtree", refuse)
    res = _run(_declared(), tmp_path, dry_run=False)
    assert res.status == "error"
    assert f"errno={errno.EACCES}" in res.error
    assert res.error.startswith("landing-aged:")
    assert aged.exists()
