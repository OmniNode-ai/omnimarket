# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep the newest pre-push snapshot cache entries and remove the rest (OMN-24613).

Each prepared entry is about 1.1G (tree plus venv); an unbounded cache filled a lab
host root disk. The entry just written is never removed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Final

from omnimarket.nodes.node_prepush_snapshot_prune_effect.env_layout import (
    ENVS_DIR,
    env_lock,
)
from omnimarket.nodes.node_prepush_snapshot_prune_effect.models.model_prepush_snapshot_prune_request import (
    ModelPrepushSnapshotPruneRequest,
)
from omnimarket.nodes.node_prepush_snapshot_prune_effect.models.model_prepush_snapshot_prune_result import (
    ModelPrepushSnapshotPruneResult,
)

KEEP_PREPARED_ENTRIES: Final[int] = 10
_CACHE_ENV: Final[str] = "PREPUSH_SNAPSHOT_CACHE_ROOT"


def cache_root() -> Path:
    """The snapshot cache root: the environment override, else the user cache."""
    return Path(
        os.environ.get(_CACHE_ENV, Path.home() / ".cache/onex/prepush-snapshots")
    ).expanduser()


class HandlerPrepushSnapshotPrune:
    def handle(
        self, request: ModelPrepushSnapshotPruneRequest
    ) -> ModelPrepushSnapshotPruneResult:
        cache_root, keep_entry = Path(request.cache_root), Path(request.keep_entry)
        entries = sorted(
            (
                p
                for p in cache_root.iterdir()
                if p.is_dir() and not p.is_symlink() and p.name != ENVS_DIR
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        survivors = {keep_entry, *entries[: request.keep_newest]}
        removed = [p for p in entries if p not in survivors]
        for old in removed:
            shutil.rmtree(old, ignore_errors=True)
        if removed:
            # Each tree was a git worktree of some clone; drop the dangling records.
            subprocess.run(
                ["git", "-C", request.root, "worktree", "prune"],
                capture_output=True,
                check=False,
            )
        _remove_unlinked_envs(cache_root)
        return ModelPrepushSnapshotPruneResult(removed=[str(p) for p in removed])


def _remove_unlinked_envs(cache_root: Path) -> None:
    """Remove each shared environment that no entry's ``venv`` links to."""
    for env_dir in list((cache_root / ENVS_DIR).glob("*")):
        if not env_dir.is_dir():
            continue
        with env_lock(env_dir):
            links = cache_root.glob("*/venv")
            if env_dir.resolve() not in {p.resolve() for p in links if p.is_symlink()}:
                shutil.rmtree(env_dir, ignore_errors=True)


def prune_cache(*, cache_root: Path, keep_entry: Path, root: Path) -> list[Path]:
    """Remove all but the newest KEEP_PREPARED_ENTRIES entries; never keep_entry."""
    request = ModelPrepushSnapshotPruneRequest(
        cache_root=str(cache_root),
        keep_entry=str(keep_entry),
        root=str(root),
        keep_newest=KEEP_PREPARED_ENTRIES,
    )
    return [Path(p) for p in HandlerPrepushSnapshotPrune().handle(request).removed]
