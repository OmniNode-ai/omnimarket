# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The git reads of the overlay required check (OMN-26490): the nodes a branch adds and the history of the overlays checkout."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

NODES_DIR = "src/omnimarket/nodes"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout


def _node_dirs(repo: Path, ref: str) -> set[str]:
    listing = _git(repo, "ls-tree", "-d", "--name-only", ref, f"{NODES_DIR}/")
    return {
        Path(line).name
        for line in listing.splitlines()
        if Path(line).name.startswith("node_")
    }


def _merge_base(repo: Path, base_ref: str) -> str:
    """The merge base of ``base_ref`` and HEAD; raises ``ValueError`` when git cannot compute one."""
    try:
        return _git(repo, "merge-base", base_ref, "HEAD").strip()
    except subprocess.CalledProcessError as exc:
        cause = exc.stderr.strip() or "no common commit, or a clone too shallow"
        raise ValueError(f"git merge-base {base_ref} HEAD: {cause}") from exc


def added_node_names(repo: Path, base_ref: str) -> tuple[str, ...]:
    """The ``node_*`` directories the head holds that its merge base with ``base_ref`` does not, sorted.

    A node that ``base_ref`` removed after the branch forked is not one the branch adds.
    """
    base = _merge_base(repo, base_ref)
    return tuple(sorted(_node_dirs(repo, "HEAD") - _node_dirs(repo, base)))


def changed_node_names(repo: Path, base_ref: str) -> tuple[str, ...]:
    """The ``node_*`` directories whose ``contract.yaml`` the head adds or changes against ``base_ref``, sorted."""
    listing = _git(
        repo,
        "diff",
        "--name-only",
        "--diff-filter=AM",
        base_ref,
        "HEAD",
        "--",
        f"{NODES_DIR}/*/contract.yaml",
    )
    return tuple(
        sorted(
            {
                Path(line).parent.name
                for line in listing.splitlines()
                if Path(line).parent.name.startswith("node_")
            }
        )
    )


def python_changed_node_names(repo: Path, base_ref: str) -> tuple[str, ...]:
    """The ``node_*`` directories the head holds with a ``.py`` file added or changed against ``base_ref``, sorted."""
    listing = _git(
        repo,
        "diff",
        "--name-only",
        "--diff-filter=AMR",
        base_ref,
        "HEAD",
        "--",
        f"{NODES_DIR}/*.py",
    )
    names = {
        Path(line).relative_to(NODES_DIR).parts[0] for line in listing.splitlines()
    }
    return tuple(sorted(name for name in names if name.startswith("node_")))


def python_files_at(repo: Path, ref: str, node: str) -> tuple[str, ...]:
    """The repo paths of the node's ``.py`` files at ``ref``; empty when the ref holds no such node."""
    listing = _git(repo, "ls-tree", "-r", "--name-only", ref, f"{NODES_DIR}/{node}/")
    return tuple(line for line in listing.splitlines() if line.endswith(".py"))


def source_at(repo: Path, ref: str, path: str) -> str | None:
    """The text of ``path`` at ``ref``, or ``None`` when the ref holds no such file."""
    if not _git(repo, "ls-tree", "--name-only", ref, "--", path).strip():
        return None
    return _git(repo, "show", f"{ref}:{path}")


def merged_pr_adds_overlay(checkout: Path, pr: int, overlay_id: str) -> bool:
    """True when a commit on the checkout's HEAD names ``(#pr)`` and added ``overlays/<overlay_id>/overlay.yaml``.

    A squash merge carries the number as the trailing ``(#n)`` of its subject, so a number no commit on main carries is an
    unmerged one, and a merged one that added another document is an unrelated one. The checkout must hold the history.
    """
    path = f"overlays/{overlay_id}/overlay.yaml"
    commits = _git(
        checkout, "log", "--format=%H", "--fixed-strings", f"--grep=(#{pr})"
    ).split()
    for commit in commits:
        added = _git(
            checkout,
            "diff-tree",
            "--root",
            "--no-commit-id",
            "--name-only",
            "--diff-filter=A",
            "-r",
            commit,
        ).splitlines()
        if path in added:
            return True
    return False


def first_commit_subject(repo: Path, node: str) -> str:
    """The subject of the commit that first added the node's contract, or ``""``."""
    subjects = _git(
        repo,
        "log",
        "--diff-filter=A",
        "--format=%s",
        "--",
        f"{NODES_DIR}/{node}/contract.yaml",
    ).splitlines()
    return subjects[-1] if subjects else ""
