# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers of the dod_evidence binds check: the contract file and its base version through git (OMN-20032)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def _git_env() -> dict[str, str]:
    """Environment without the git location variables a hook exports, so ``-C`` is honoured."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}


def read_file(path: Path, load: Callable[[Path], str] = Path.read_text) -> str:
    return load(path)


def git_show(root: Path, ref: str, rel: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{rel}"],
        capture_output=True,
        text=True,
        check=False,
        env=_git_env(),
    )
    return proc.stdout if proc.returncode == 0 else None


def _git_ok(root: Path, *args: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            check=False,
            env=_git_env(),
        ).returncode
        == 0
    )


def effective_base(root: Path, base_ref: str) -> str:
    """The ref this pull request's own change is measured against.

    CI checks out the pull request merge commit, whose first parent is the current base tip.
    When the base moved past ``base_ref``, diffing against ``base_ref`` would judge the
    base's own newer contracts as this pull request's change; the first parent is exact.
    While a merge waits for its commit (the pre-commit hook, ``base_ref`` ``HEAD``), what the
    merged-in side brought is that side's change, so the staged merge is judged against it.
    """
    if base_ref == "HEAD" and _git_ok(
        root, "rev-parse", "--verify", "-q", "MERGE_HEAD"
    ):
        return "MERGE_HEAD"
    if _git_ok(root, "rev-parse", "--verify", "-q", "HEAD^2") and _git_ok(
        root, "merge-base", "--is-ancestor", base_ref, "HEAD^1"
    ):
        return "HEAD^1"
    return base_ref


def changed_contracts(root: Path, base_ref: str) -> list[str]:
    diff = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "diff",
            "--name-only",
            "--diff-filter=AM",
            base_ref,
            "--",
            "contracts",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=_git_env(),
    )
    return [
        p
        for p in diff.stdout.split()
        if Path(p).name.startswith("OMN-") and p.endswith(".yaml")
    ]
