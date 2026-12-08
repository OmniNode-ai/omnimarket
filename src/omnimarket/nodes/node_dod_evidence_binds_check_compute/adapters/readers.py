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
