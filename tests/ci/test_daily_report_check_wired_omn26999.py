# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26999: the daily report check runs in a required job and a pre-commit hook.

The check (node_daily_report_check_compute) diffs the customer-path step scores of two days and refuses a report
that carries the beta board count as a readiness measure. Its known-good and known-bad samples run in the required
"CI Summary" rollup (ci.yml lint-group-6, which `lint` aggregates) and in a pre-commit hook. Known good: the wired
repository passes. Known bad: a ci.yml or hook config without the reference is refused.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
HANDLER = (
    "src/omnimarket/nodes/node_daily_report_check_compute/handlers/"
    "handler_daily_report_check.py"
)
SAMPLES_TEST = "tests/nodes/node_daily_report_check_compute/test_daily_report_check.py"
REQUIRED_JOB = "lint-group-6"


def ci_job_runs_samples(ci: dict[str, Any], job: str) -> bool:
    steps = ci.get("jobs", {}).get(job, {}).get("steps", [])
    return any(SAMPLES_TEST in str(step.get("run", "")) for step in steps)


def hooks_running_samples(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        hook
        for repo in config.get("repos", [])
        for hook in repo.get("hooks", [])
        if SAMPLES_TEST in str(hook.get("entry", ""))
    ]


def test_required_lint_job_runs_the_daily_report_samples() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci_job_runs_samples(ci, REQUIRED_JOB)
    assert REQUIRED_JOB in ci["jobs"]["lint"]["needs"]


def test_pre_commit_hook_runs_the_daily_report_samples() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = hooks_running_samples(config)
    assert hooks
    assert all(re.search(hook["files"], HANDLER) for hook in hooks)


def test_refuses_a_ci_job_and_hook_config_that_do_not_run_the_samples() -> None:
    assert not ci_job_runs_samples(
        {"jobs": {REQUIRED_JOB: {"steps": [{"run": "echo nothing"}]}}}, REQUIRED_JOB
    )
    assert not ci_job_runs_samples({"jobs": {}}, REQUIRED_JOB)
    assert not hooks_running_samples(
        {"repos": [{"hooks": [{"entry": "uv run pytest tests/other.py"}]}]}
    )


def test_the_handler_and_samples_exist() -> None:
    assert (ROOT / HANDLER).is_file()
    assert (ROOT / SAMPLES_TEST).is_file()
