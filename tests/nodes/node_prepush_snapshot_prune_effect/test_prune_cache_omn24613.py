# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-push snapshot cache keeps its newest entries and never the one just written (OMN-24613)."""

from __future__ import annotations

import os
from pathlib import Path

from omnimarket.nodes.node_prepush_snapshot_prune_effect import cache_root, prune_cache
from omnimarket.nodes.node_prepush_snapshot_prune_effect.handlers.handler_prepush_snapshot_prune import (
    KEEP_PREPARED_ENTRIES,
)


def _entries(root: Path, count: int) -> list[Path]:
    made = []
    for i in range(count):
        entry = root / f"sha{i:02d}"
        entry.mkdir(parents=True)
        os.utime(entry, (1_000_000 + i, 1_000_000 + i))
        made.append(entry)
    return made


def test_prune_cache_keeps_only_the_newest_entries(tmp_path: Path) -> None:
    made = _entries(tmp_path / "cache", 15)
    removed = prune_cache(
        cache_root=tmp_path / "cache", keep_entry=made[0], root=tmp_path
    )
    left = {p.name for p in (tmp_path / "cache").iterdir()}
    assert len(removed) == 4
    assert left == {made[0].name, *(p.name for p in made[-KEEP_PREPARED_ENTRIES:])}


def test_prune_cache_below_the_bound_removes_nothing(tmp_path: Path) -> None:
    made = _entries(tmp_path / "cache", 3)
    assert (
        prune_cache(cache_root=tmp_path / "cache", keep_entry=made[0], root=tmp_path)
        == []
    )


def test_cache_root_reads_the_environment_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PREPUSH_SNAPSHOT_CACHE_ROOT", str(tmp_path))
    assert cache_root() == tmp_path
