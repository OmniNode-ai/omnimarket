# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The canonical architecture ratchet runs in a job CI Summary requires, and as a check-only hook (OMN-28642)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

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
    assert "pull_request.base.sha" in step["env"]["BASE"]
    assert "merge_group.base_sha" in step["env"]["BASE"]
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
