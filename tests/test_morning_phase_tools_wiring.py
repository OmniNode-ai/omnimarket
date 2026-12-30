# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep the existing morning tools guard on every commit and required CI run."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.base import (
    ModelNoInput,
    MorningToolRefusalError,
)
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.catalog import (
    kb_worktree_prepare,
)
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.context import (
    ModelMorningToolContext,
)
from tests.ci.lint_jobs import lint_jobs

ROOT = Path(__file__).resolve().parents[1]
GUARD = (
    "tests/nodes/node_morning_ground_state_orchestrator/"
    "test_morning_phase_tools_guard.py"
)
WIRING = "tests/test_morning_phase_tools_wiring.py"


@pytest.mark.unit
def test_morning_phase_tools_wiring_pre_commit() -> None:
    # OMN-22364: the guard left the commit stage (stages: [manual]); the required
    # CI lint step pinned below is its enforcement, and
    # tests/ci/test_precommit_commit_budget.py registers it.
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        hook
        for repo in config["repos"]
        if repo["repo"] == "local"
        for hook in repo["hooks"]
        if GUARD in shlex.split(hook.get("entry", ""))
    ]
    assert hooks, "pre-commit must run the existing morning phase tools guard"
    for hook in hooks:
        assert WIRING in shlex.split(hook["entry"])
        assert hook["always_run"] is True
        assert hook["pass_filenames"] is False
        assert hook["stages"] == ["manual"]
        assert "files" not in hook
        assert "exclude" not in hook
    assert not config.get("files")
    assert not config.get("exclude")


@pytest.mark.unit
def test_morning_phase_tools_wiring_required_ci() -> None:
    config = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    # lint is an existing strict gate of CI Summary, including docs-only PRs.
    job = next(
        job
        for job in lint_jobs(config)
        if any(GUARD in step.get("run", "") for step in job.get("steps", []))
    )
    assert job.get("if") in (
        None,
        "always()",
        "${{ !github.event.pull_request.draft }}",
        "always() && !github.event.pull_request.draft",
    )
    assert "paths" not in job
    assert "paths-ignore" not in job
    assert not job.get("continue-on-error", False)
    events = config.get("on", config.get(True))
    for event in ("pull_request", "push"):
        assert "paths" not in (events[event] or {})
        assert "paths-ignore" not in (events[event] or {})
    steps = [step for step in job["steps"] if GUARD in step.get("run", "")]
    assert steps, "required CI lint job must run the existing morning phase tools guard"
    for step in steps:
        assert GUARD in shlex.split(step["run"])
        assert WIRING in shlex.split(step["run"])
        assert "if" not in step
        assert not step.get("continue-on-error", False)


# --- kb_worktree_prepare against a moved worktree and a squash-merged branch (OMN-18071) ----


def _git(repo: Path, *args: str) -> str:
    import os
    import subprocess

    from omnibase_core.validators.no_unguarded_git_subprocess import (
        scrub_git_location_env,
    )

    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _kb_clone(tmp_path: Path) -> Path:
    clone = tmp_path / "real" / "knowledge-clone"
    clone.mkdir(parents=True)
    _git(clone, "init", "--quiet", "-b", "main")
    _git(clone, "config", "user.email", "t@example.com")
    _git(clone, "config", "user.name", "T")
    (clone / "a.txt").write_text("one\n")
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "-m", "one")
    _git(clone, "remote", "add", "origin", "https://example.com/knowledge-base.git")
    _git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    return clone


def _kb_ctx(tmp_path: Path, clone: Path, worktree: Path) -> ModelMorningToolContext:
    return ModelMorningToolContext(
        phase_label="ground-state",
        date="2026-12-14",
        publish=False,
        root=tmp_path,
        ledger_path=tmp_path / "ledger.md",
        kb_clone=clone,
        kb_worktree=worktree,
        kb_branch="automation/today",
        kb_origin_pattern="knowledge",
        commit_prefix="docs(OMN-1):",
        artifacts={},
        commands={"kb_clone_refresh_command": ["true"]},
    )


def _advance_base(clone: Path, name: str, text: str) -> None:
    (clone / name).write_text(text)
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "-m", f"squash {name}")
    _git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.mark.unit
def test_worktree_reached_through_a_symlink_is_this_clones_worktree(
    tmp_path: Path,
) -> None:
    clone = _kb_clone(tmp_path)
    real = tmp_path / "real" / "trees"
    real.mkdir(parents=True)
    _git(clone, "worktree", "add", "--quiet", str(real / "kb"), "-b", "old", "HEAD")
    (tmp_path / "moved").symlink_to(real, target_is_directory=True)

    result = kb_worktree_prepare(
        _kb_ctx(tmp_path, clone, tmp_path / "moved" / "kb"), ModelNoInput()
    )

    assert result["action"] == "rebranched"


@pytest.mark.unit
def test_branch_squashed_onto_base_is_landed_not_unmerged(tmp_path: Path) -> None:
    clone = _kb_clone(tmp_path)
    wt = tmp_path / "real" / "wt"
    _git(clone, "worktree", "add", "--quiet", str(wt), "-b", "old", "HEAD")
    (wt / "b.txt").write_text("work\n")
    _git(wt, "add", ".")
    _git(wt, "config", "user.email", "t@example.com")
    _git(wt, "config", "user.name", "T")
    _git(wt, "commit", "--quiet", "-m", "branch work")
    # the same change lands on base as a squash: a different commit, identical content
    _advance_base(clone, "b.txt", "work\n")

    result = kb_worktree_prepare(_kb_ctx(tmp_path, clone, wt), ModelNoInput())

    assert result["action"] == "rebranched"


@pytest.mark.unit
def test_target_branch_squashed_onto_base_is_landed(tmp_path: Path) -> None:
    clone = _kb_clone(tmp_path)
    _git(clone, "config", "user.email", "t@example.com")
    _git(clone, "config", "user.name", "T")
    wt = tmp_path / "real" / "wt"
    _git(clone, "worktree", "add", "--quiet", str(wt), "-b", "old", "HEAD")
    _git(clone, "branch", "automation/today", "HEAD")
    other = tmp_path / "real" / "other"
    _git(clone, "worktree", "add", "--quiet", str(other), "automation/today")
    (other / "c.txt").write_text("target\n")
    _git(other, "add", ".")
    _git(
        other,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=T",
        "commit",
        "--quiet",
        "-m",
        "target work",
    )
    _git(clone, "worktree", "remove", "--force", str(other))
    _advance_base(clone, "c.txt", "target\n")

    result = kb_worktree_prepare(_kb_ctx(tmp_path, clone, wt), ModelNoInput())

    assert result["action"] == "rebranched"


@pytest.mark.unit
def test_branch_with_work_absent_from_base_is_still_refused(tmp_path: Path) -> None:
    clone = _kb_clone(tmp_path)
    wt = tmp_path / "real" / "wt"
    _git(clone, "worktree", "add", "--quiet", str(wt), "-b", "old", "HEAD")
    (wt / "b.txt").write_text("work\n")
    _git(wt, "add", ".")
    _git(
        wt,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=T",
        "commit",
        "--quiet",
        "-m",
        "branch work",
    )
    _advance_base(clone, "b.txt", "different\n")

    with pytest.raises(MorningToolRefusalError, match="unmerged work"):
        kb_worktree_prepare(_kb_ctx(tmp_path, clone, wt), ModelNoInput())
