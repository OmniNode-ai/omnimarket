# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers of the public boundary check: what a change adds against its base, through git (OMN-27154)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    ModelAddedLine,
)

_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
_NODES_PREFIX = "src/omnimarket/nodes/"
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def resolves(root: Path, ref: str) -> bool:
    return (
        _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").returncode == 0
    )


def effective_base(root: Path, base_ref: str) -> str:
    """The ref this change is measured against: the merge base with HEAD, or the merge's own side."""
    if base_ref == "HEAD" and resolves(root, "MERGE_HEAD"):
        return "MERGE_HEAD"
    # Merging the moved base into a branch: what the base tip carries is not this change.
    if (
        resolves(root, "MERGE_HEAD")
        and resolves(root, base_ref)
        and _git(root, "merge-base", "--is-ancestor", base_ref, "MERGE_HEAD").returncode
        == 0
    ):
        return "MERGE_HEAD"
    # A hosted pull-request checkout is a merge commit whose first parent is the base branch tip.
    # When the base moved past the recorded base ref, what that tip carries is not this change.
    parents = _git(root, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    if len(parents) == 3 and parents[1] != base_ref:
        first = parents[1]
        if _git(root, "merge-base", "--is-ancestor", base_ref, first).returncode == 0:
            return first
    merged = _git(root, "merge-base", base_ref, "HEAD")
    return merged.stdout.strip() if merged.returncode == 0 else base_ref


def added_lines(root: Path, base_ref: str) -> tuple[ModelAddedLine, ...]:
    """Lines of text files the working tree adds against the base (staged changes included)."""
    diff = _git(root, "diff", "--unified=0", "--no-color", "--no-ext-diff", base_ref)
    if diff.returncode != 0:
        raise RuntimeError(f"git diff {base_ref} failed: {diff.stderr.strip()}")
    out: list[ModelAddedLine] = []
    path = ""
    for raw in diff.stdout.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("+") and path:
            out.append(ModelAddedLine(path=path, text=raw[1:]))
    return tuple(out)


def added_node_names(root: Path, base_ref: str) -> tuple[str, ...]:
    """Node packages that hold a file the change adds and that the base did not hold."""
    diff = _git(
        root, "diff", "--name-only", "--diff-filter=A", base_ref, "--", _NODES_PREFIX
    )
    if diff.returncode != 0:
        raise RuntimeError(f"git diff {base_ref} failed: {diff.stderr.strip()}")
    names = {
        p[len(_NODES_PREFIX) :].split("/")[0]
        for p in diff.stdout.split()
        if "/" in p[len(_NODES_PREFIX) :]
    }
    held = _git(root, "ls-tree", "--name-only", base_ref, _NODES_PREFIX)
    base_names = {Path(p).name for p in held.stdout.split()}
    return tuple(sorted(names - base_names))
