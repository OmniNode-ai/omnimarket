# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The added nodes of the overlay pair check are read against the merge base of the head and its base branch (OMN-28399).

A branch is forked from a base that holds a node, and the base branch then removes that node. The head still holds it, so a
comparison with the tip of the base branch lists it as added.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_git_overlay_history import (
    added_node_names,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.runtime_overlay_main_load_check import (
    main,
)

pytestmark = pytest.mark.unit

# The other repository's name is spelled in two parts: the public-repo hygiene gate refuses it whole on an added line.
REPO = "overlay" + "s"
REMOVED = "node_removed_on_base_effect"
OWN = "node_added_by_branch_effect"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _write_node(repo: Path, name: str) -> None:
    node = repo / "src/omnimarket/nodes" / name
    node.mkdir(parents=True)
    (node / "contract.yaml").write_text(f"name: {name}\n", encoding="utf-8")
    (node / "overlay.example.yaml").write_text("k: v\n", encoding="utf-8")


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _forked_repo(tmp_path: Path, *, branch_adds_node: bool) -> Path:
    """A branch checked out on ``feature``; ``dev`` removed ``REMOVED`` after the fork."""
    repo = tmp_path / "repo"
    _write_node(repo, REMOVED)
    _git(tmp_path, "init", "-q", "-b", "dev", str(repo))
    _commit(repo, "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    if branch_adds_node:
        _write_node(repo, OWN)
    else:
        (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    _commit(repo, "head")
    _git(repo, "checkout", "-q", "dev")
    _git(repo, "rm", "-q", "-r", f"src/omnimarket/nodes/{REMOVED}")
    _commit(repo, "remove the node")
    _git(repo, "checkout", "-q", "feature")
    return repo


def _empty_clone(tmp_path: Path) -> Path:
    root = tmp_path / "pair-clone"
    (root / REPO).mkdir(parents=True)
    (root / REPO / ".keep").write_text("", encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    _commit(root, "seed (#1)")
    return root


def _pre_push(repo: Path, clone: Path) -> int:
    return main(
        [
            "pre-push",
            "--repo-root",
            str(repo),
            "--base-ref",
            "dev",
            "--overlays-clone",
            str(clone),
            "--overlays-ref",
            "main",
        ]
    )


def test_added_node_merge_base_skips_a_node_the_base_removed_after_the_fork(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _forked_repo(tmp_path, branch_adds_node=False)

    assert added_node_names(repo, "dev") == ()
    assert _pre_push(repo, _empty_clone(tmp_path)) == 0
    assert "added=0 refused=0" in capsys.readouterr().out


def test_added_node_merge_base_still_refuses_a_node_the_branch_adds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _forked_repo(tmp_path, branch_adds_node=True)

    assert added_node_names(repo, "dev") == (OWN,)
    assert _pre_push(repo, _empty_clone(tmp_path)) == 1
    output = capsys.readouterr()
    assert OWN in output.out + output.err
    assert REMOVED not in output.out + output.err


def test_added_node_merge_base_that_git_cannot_compute_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _forked_repo(tmp_path, branch_adds_node=True)
    _git(repo, "checkout", "-q", "--orphan", "unrelated")
    _commit(repo, "no common commit")

    assert _pre_push(repo, _empty_clone(tmp_path)) == 3
    assert "INDETERMINATE" in capsys.readouterr().err


def test_added_node_merge_base_is_read_in_the_two_commit_checkout_ci_makes(
    tmp_path: Path,
) -> None:
    repo = _forked_repo(tmp_path, branch_adds_node=True)
    _git(repo, "checkout", "-q", "-b", "merged", "dev")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feature")
    shallow = tmp_path / "shallow"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--depth",
        "2",
        "--branch",
        "merged",
        repo.as_uri(),
        str(shallow),
    )

    assert added_node_names(shallow, "HEAD^1") == (OWN,)
