# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The canonical architecture ratchet runs in a job CI Summary requires, and as a check-only hook (OMN-28642)."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
FACTS = "node_canonical_architecture_facts_effect"
CHECK = "node_canonical_architecture_check_compute"


def test_a_job_that_ci_summary_needs_runs_the_check_against_the_merge_base() -> None:
    jobs = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )["jobs"]
    homes = [
        (key, step)
        for key, job in jobs.items()
        for step in job.get("steps", [])
        if f"node {CHECK} " in step.get("run", "")
    ]
    ((key, step),) = homes
    assert key in jobs["ci-summary"]["needs"]
    assert "continue-on-error" not in step
    assert "if" not in step
    assert step["env"]["BASE"] == (
        "${{ github.base_ref && format('origin/{0}', github.base_ref) || github.event.merge_group.base_sha || 'origin/dev' }}"
    )
    assert "pull_request.created_at" in step["env"]["OPENED_AT"]
    assert "merge_group.head_ref" in step["env"]["QUEUE_REF"]
    assert '"opened_at"' in step["run"]
    lines = step["run"].splitlines()
    facts = next(i for i, line in enumerate(lines) if f"node {FACTS} " in line)
    check = next(i for i, line in enumerate(lines) if f"node {CHECK} " in line)
    assert facts < check
    assert "|| true" not in step["run"]
    checkout = next(s for s in jobs[key]["steps"] if "checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0


def test_the_pre_commit_hooks_read_the_staged_change_and_only_check() -> None:
    config = yaml.safe_load(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"]]
    ids = [hook["id"] for hook in hooks]
    facts = ids.index("canonical-architecture-facts")
    check = ids.index("canonical-architecture-check")
    assert check == facts + 1
    assert hooks[facts]["entry"].endswith(f" node {FACTS}")
    assert f" node {CHECK} --input " in hooks[check]["entry"]
    for hook in (hooks[facts], hooks[check]):
        assert hook["stages"] == ["pre-commit"]
        assert hook["pass_filenames"] is False


def test_the_hooks_run_where_the_workspace_holds_another_omnimarket(
    tmp_path: Path,
) -> None:
    """A lab host names its workspace in OMNIBASE_PATH; the hooks judge with this checkout's nodes all the same."""
    env = scrub_git_location_env(os.environ)
    git = ("git", "-c", "user.name=ci", "-c", "user.email=ci@example.invalid", "-C")
    clone, repo = tmp_path / "workspace/omnimarket", tmp_path / "repo"
    for path in (clone, repo):
        path.mkdir(parents=True)
        for args in (
            ["init", "-q", "-b", "dev"],
            ["commit", "-q", "--allow-empty", "-m", "a"],
        ):
            subprocess.run([*git, str(path), *args], check=True, env=env)
    (repo / "pick.py").write_text(
        "def pick(rows):\n    return rows[:3]\n", encoding="utf-8"
    )
    subprocess.run([*git, str(repo), "add", "-A"], check=True, env=env)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"root": str(repo), "base": "dev"}), encoding="utf-8")
    facts, check = (
        shlex.split(hook["entry"])
        for repo_entry in yaml.safe_load(
            (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        )["repos"]
        for hook in repo_entry["hooks"]
        if hook["id"].startswith("canonical-architecture-")
    )
    facts += ["--input", str(request)]
    check[-1] = str(repo / check[-1])
    done = [
        subprocess.run(
            command,
            cwd=REPO_ROOT,
            env={**env, "OMNIBASE_PATH": str(clone.parent)},
            capture_output=True,
            text=True,
            check=False,
        )
        for command in (facts, check)
    ]
    assert done[0].returncode == 0, done[0].stderr
    assert done[1].returncode == 1
    assert "pick.py:1: [logic-outside-nodes] pick " in done[1].stderr
