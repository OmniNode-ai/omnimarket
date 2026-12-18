# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25728: the pin-supersede rule is installed, not just merged.

The handler (handler_dev_tag_pin_supersede.py) and its rule tests were merged
with no required job and no pre-commit hook naming either, so the ruling
audit counted the path as unwired. The rule tests run in the required
"CI Summary" rollup (ci.yml lint-group-6, which `lint` aggregates) and in a
pre-commit hook. Known good: the wired repository passes. Known bad: a ci.yml
or hook config without the reference is refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
HANDLER = (
    "src/omnimarket/nodes/node_dev_tag_pin_mover_compute/handlers/"
    "handler_dev_tag_pin_supersede.py"
)
RULE_TEST = "tests/nodes/node_dev_tag_pin_mover_compute/test_pin_supersede_omn25728.py"
REQUIRED_JOB = "lint-group-6"


def ci_job_runs_rule_test(ci: dict, job: str) -> bool:
    steps = ci.get("jobs", {}).get(job, {}).get("steps", [])
    return any(RULE_TEST in str(step.get("run", "")) for step in steps)


def hook_runs_rule_test(config: dict) -> bool:
    return any(
        RULE_TEST in str(hook.get("entry", ""))
        for repo in config.get("repos", [])
        for hook in repo.get("hooks", [])
    )


def test_required_lint_job_runs_the_supersede_rule_test() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci_job_runs_rule_test(ci, REQUIRED_JOB)
    assert REQUIRED_JOB in ci["jobs"]["lint"]["needs"]


def test_pre_commit_hook_runs_the_supersede_rule_test() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    assert hook_runs_rule_test(config)


def test_hook_scope_covers_the_handler() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        h
        for repo in config["repos"]
        for h in repo.get("hooks", [])
        if RULE_TEST in str(h.get("entry", ""))
    ]
    assert hooks
    import re

    assert all(re.search(h["files"], HANDLER) for h in hooks)


def test_refuses_a_ci_job_and_hook_config_that_do_not_run_it() -> None:
    assert not ci_job_runs_rule_test(
        {"jobs": {REQUIRED_JOB: {"steps": [{"run": "echo nothing"}]}}}, REQUIRED_JOB
    )
    assert not ci_job_runs_rule_test({"jobs": {}}, REQUIRED_JOB)
    assert not hook_runs_rule_test(
        {"repos": [{"hooks": [{"entry": "uv run pytest tests/other.py"}]}]}
    )


def test_the_handler_and_rule_test_exist() -> None:
    assert (ROOT / HANDLER).is_file()
    assert (ROOT / RULE_TEST).is_file()
