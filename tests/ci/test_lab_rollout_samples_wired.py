# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rollout samples run in CI and in pre-commit (OMN-27589)."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests.ci.lint_jobs import check_job

_ROOT = Path(__file__).resolve().parents[2]
_SAMPLES = "tests/ci/test_lab_rollout_samples.py"


def test_ci_job_runs_the_samples() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text())
    job = check_job(workflow, "lab-rollout-samples")
    assert any(_SAMPLES in str(step.get("run", "")) for step in job["steps"])


def test_precommit_hook_runs_the_samples() -> None:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text())
    hooks = {h["id"]: h for repo in config["repos"] for h in repo["hooks"]}
    assert _SAMPLES in hooks["lab-rollout-samples"]["entry"]
