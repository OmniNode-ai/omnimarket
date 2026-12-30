# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: the hard-issue route check is installed, not just merged.

The required lint job (ci.yml lint-group-6, aggregated by `lint` and the CI Summary rollup)
and a pre-commit hook both run the check module and its sample tests. Known good: the wired
repository passes. Known bad: a ci.yml or hook config without the reference is refused.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MODULE = "omnimarket.handlers.routing.hard_issue_route_check"
MODULE_FILE = "src/omnimarket/handlers/routing/hard_issue_route_check.py"
RULE_TEST = "tests/unit/delegation/test_hard_issue_route_omn27099.py"
REQUIRED_JOB = "lint-group-6"


def _runs_check(text: str) -> bool:
    return MODULE in text and RULE_TEST in text


def ci_job_runs_check(ci: dict, job: str) -> bool:
    steps = ci.get("jobs", {}).get(job, {}).get("steps", [])
    return any(_runs_check(str(step.get("run", ""))) for step in steps)


def hooks_running_check(config: dict) -> list[dict]:
    return [
        hook
        for repo in config.get("repos", [])
        for hook in repo.get("hooks", [])
        if _runs_check(str(hook.get("entry", "")))
    ]


def test_required_lint_job_runs_the_check_and_its_samples() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci_job_runs_check(ci, REQUIRED_JOB)
    assert REQUIRED_JOB in ci["jobs"]["lint"]["needs"]


def test_pre_commit_hook_runs_the_check_and_its_samples() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = hooks_running_check(config)
    assert hooks
    assert all(MODULE_FILE and re.search(h["files"], MODULE_FILE) for h in hooks)
    assert all(h.get("stages") == ["pre-commit"] for h in hooks)


def test_refuses_config_that_does_not_run_the_check() -> None:
    assert not ci_job_runs_check(
        {"jobs": {REQUIRED_JOB: {"steps": [{"run": "echo nothing"}]}}}, REQUIRED_JOB
    )
    assert not ci_job_runs_check({"jobs": {}}, REQUIRED_JOB)
    assert not hooks_running_check(
        {"repos": [{"hooks": [{"entry": "uv run pytest tests/other.py"}]}]}
    )


def test_the_module_and_sample_test_exist() -> None:
    assert (ROOT / MODULE_FILE).is_file()
    assert (ROOT / RULE_TEST).is_file()
