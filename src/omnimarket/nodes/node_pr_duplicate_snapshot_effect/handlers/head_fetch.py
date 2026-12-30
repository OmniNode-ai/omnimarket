# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bring a new branch pushed from another host into the clone the duplicate guard reads (OMN-27013)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path


def fetch_head_ref(
    git: Callable[..., str | None],
    repo_dir: Path | None,
    head_ref: str,
    timeout: int,
) -> None:
    """Fetch ``refs/heads/<head_ref>`` into ``refs/remotes/origin/<head_ref>``, the way the base is refreshed.

    A missing clone, a failed fetch or a branch absent from origin changes nothing: the caller reads the ref
    afterwards and raises its own unchecked error when it is still not there.
    """
    if repo_dir is None or not repo_dir.is_dir():
        return
    git(
        repo_dir,
        "fetch",
        "--no-tags",
        "--quiet",
        "origin",
        f"+refs/heads/{head_ref}:refs/remotes/origin/{head_ref}",
        timeout=timeout,
    )
