# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge the destination of a tar extract or unzip.

An archive unpacked over a folder follows the links already in it. A destination is refused when
it resolves into a canonical clone, contains one, or holds a link that does either.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_stale_code_copy_effect.handlers.code_copies import git_read


def _clone_reached(
    path: Path, clones: Sequence[Path], registry_root: Path, timeout_s: float
) -> str:
    """Why writing at a resolved path would reach a clone, or ```` when it would not."""
    for clone in clones:
        if clone.is_relative_to(path):
            return f"{path} holds the clone {clone}"
    for ancestor in (path, *path.parents):
        if (ancestor / ".git").is_file():
            return ""  # a linked worktree
        if ancestor in clones:
            # The registry root holds worktrees and scratch in paths git ignores.
            if ancestor == registry_root and (
                git_read(
                    registry_root, timeout_s, "check-ignore", "-q", "--", str(path)
                )[0]
                == 0
            ):
                return ""
            return f"{path} is inside the clone {ancestor}"
    return ""


def judge_destination(
    destination: Path,
    clones: Sequence[Path],
    registry_root: Path,
    *,
    timeout_s: float,
    max_entries: int,
) -> str:
    """```` to allow an unpack into ``destination``, else the reason it is refused."""
    registry_root = registry_root.resolve()
    clones = [clone.resolve() for clone in clones]
    target = destination.resolve()
    reason = _clone_reached(target, clones, registry_root, timeout_s)
    if reason:
        return reason
    pending = [target] if target.is_dir() else []
    seen: set[Path] = set()
    entries = 0
    while pending:
        directory = pending.pop()
        if directory in seen:
            continue
        seen.add(directory)
        try:
            with os.scandir(directory) as scan:
                for entry in scan:
                    entries += 1
                    if entries > max_entries:
                        return f"more than {max_entries} entries, not all judged"
                    if entry.is_symlink():
                        linked = Path(entry.path).resolve()
                        reason = _clone_reached(
                            linked, clones, registry_root, timeout_s
                        )
                        if reason:
                            return f"link {entry.path}: {reason}"
                        if linked.is_dir():
                            pending.append(linked)
                    elif entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
        except OSError as exc:
            return f"cannot read {directory}: {type(exc).__name__}"
    return ""
