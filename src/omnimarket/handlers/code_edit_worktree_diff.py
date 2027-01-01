# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The diff of one worktree, with a failed git read surfaced (OMN-28279)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DiffReadError,
)


def read_worktree_diff(root: Path, env: dict[str, str]) -> str:
    """Tracked changes against HEAD, then each untracked file as an addition.

    Read only: the index is never touched. A git read that failed raises
    DiffReadError, which carries the text the reads did give.
    """
    git = ["git", "-C", str(root)]
    failed: list[str] = []
    tracked = subprocess.run(
        [*git, "diff", "--no-color", "HEAD"],
        capture_output=True,
        env=env,
        text=True,
        check=False,
    )
    if tracked.returncode != 0:
        failed.append(f"git diff HEAD exited {tracked.returncode}")
    listed = subprocess.run(
        [*git, "ls-files", "-o", "--exclude-standard", "-z"],
        capture_output=True,
        env=env,
        check=False,
    )
    if listed.returncode != 0:
        failed.append(f"git ls-files exited {listed.returncode}")
    parts = [tracked.stdout]
    for raw in sorted(u for u in listed.stdout.split(b"\0") if u):
        rel = raw.decode("utf-8", "replace")
        # --no-index exits 1 when the files differ, which they always do here.
        added = subprocess.run(
            [*git, "diff", "--no-color", "--no-index", "--", "/dev/null", rel],
            capture_output=True,
            env=env,
            text=True,
            check=False,
        )
        if added.returncode not in (0, 1):
            failed.append(f"git diff --no-index exited {added.returncode}")
        parts.append(added.stdout)
    if failed:
        raise DiffReadError("; ".join(failed), "".join(parts))
    return "".join(parts)


__all__ = ["read_worktree_diff"]
