# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-tree check's two git-backed steps: read the two file sets, and run the PR on the current base head (OMN-21877).

``collect_merged_tree_fact`` reads, from a clone, the files the PR changes since the merge-base and the files merged
into the base since it. ``run_merged_tree_check`` builds the merged tree (the PR head merged onto the base head in a
detached worktree), runs the required tests there and returns the check the decision reads. The run itself is placed on
a lab host through the lab run path; nothing here chooses a host.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_merged_tree import (
    ModelLandingMergedTreeCheck,
    ModelLandingMergedTreeFact,
)

#: Runs the given test paths in the given tree; returns True on a pass.
TestRunner = Callable[[Path, Sequence[str]], bool]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _names(repo: Path, *args: str) -> tuple[str, ...]:
    return tuple(
        sorted(n for n in _git(repo, "diff", "--name-only", *args).splitlines() if n)
    )


def collect_merged_tree_fact(
    repo: Path,
    base_ref: str,
    head_sha: str,
    select_tests: Callable[[tuple[str, ...]], tuple[str, ...]],
) -> ModelLandingMergedTreeFact:
    """The PR's files, the files merged into the base since the merge-base, and each side's selected tests."""
    base_head = _git(repo, "rev-parse", base_ref)
    merge_base = _git(repo, "merge-base", base_head, head_sha)
    pr_files = _names(repo, f"{merge_base}..{head_sha}")
    base_files = _names(repo, f"{merge_base}..{base_head}")
    return ModelLandingMergedTreeFact(
        base_head=base_head,
        merge_base=merge_base,
        pr_files=pr_files,
        base_files=base_files,
        pr_tests=select_tests(pr_files),
        base_tests=select_tests(base_files),
    )


def select_changed_tests(files: tuple[str, ...]) -> tuple[str, ...]:
    """The test files among the changed files; a source change maps to no test of its own here."""
    return tuple(
        f for f in files if f.startswith("tests/") and Path(f).name.startswith("test_")
    )


#: Reads the merged-tree fact of one PR key (``owner/repo#n``) at one head; None when it cannot be read.
MergedTreeReader = Callable[[str, str], ModelLandingMergedTreeFact | None]


def build_clone_merged_tree_reader(
    clone_root: Path,
    select_tests: Callable[[tuple[str, ...]], tuple[str, ...]] = select_changed_tests,
) -> MergedTreeReader:
    """The landing snapshot's merged-tree read, local to the clones under ``clone_root`` (OMN-27385).

    One PR costs five local git calls and no network read: the clone's base branch (``origin/HEAD``), the base head,
    the merge-base and the two name-only diffs. A missing clone, an unknown head or a git failure reads None, which the
    decision holds as ``merged_tree_unread``.
    """

    def read(pr: str, head_sha: str) -> ModelLandingMergedTreeFact | None:
        repo = clone_root / pr.partition("#")[0].rpartition("/")[2]
        try:
            base_ref = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
            return collect_merged_tree_fact(repo, base_ref, head_sha, select_tests)
        except (subprocess.CalledProcessError, OSError):
            return None

    return read


def run_merged_tree_check(
    repo: Path,
    base_head: str,
    head_sha: str,
    tests: Sequence[str],
    run_tests: TestRunner,
) -> ModelLandingMergedTreeCheck:
    """Apply the PR head on the base head in a detached worktree and run ``tests`` there.

    A merge that conflicts is a fail with no test run: the tree to prove does not exist.
    """
    ordered = tuple(sorted(set(tests)))
    with tempfile.TemporaryDirectory(prefix="merged-tree-") as scratch:
        tree = Path(scratch) / "tree"
        _git(repo, "worktree", "add", "--detach", str(tree), base_head)
        try:
            merged = subprocess.run(
                [
                    "git",
                    "-C",
                    str(tree),
                    "-c",
                    "user.name=merged-tree",
                    "-c",
                    "user.email=merged-tree@localhost",
                    "merge",
                    "--no-ff",
                    "--no-edit",
                    head_sha,
                ],
                capture_output=True,
                text=True,
                check=False,
                env=scrub_git_location_env(os.environ),
            )
            passed = merged.returncode == 0 and run_tests(tree, ordered)
        finally:
            _git(repo, "worktree", "remove", "--force", str(tree))
    return ModelLandingMergedTreeCheck(
        head_sha=head_sha,
        base_head=base_head,
        tests_run=ordered if passed or merged.returncode == 0 else (),
        verdict="pass" if passed else "fail",
    )


__all__ = [
    "MergedTreeReader",
    "TestRunner",
    "build_clone_merged_tree_reader",
    "collect_merged_tree_fact",
    "run_merged_tree_check",
    "select_changed_tests",
]
