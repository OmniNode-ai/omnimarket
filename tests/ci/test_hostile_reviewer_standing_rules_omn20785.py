# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hostile reviewer runs with this repository's standing rules (OMN-20785).

The schema check itself is omniintelligence's ``validate-rules``, run by the
``validate-review-rules`` pre-commit hook and its CI step. These tests pin the
wiring around it, which omnimarket cannot import omniintelligence to prove.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_RULES = ".onex/review/standing_rules.yaml"
_HOOK_ID = "validate-review-rules"


def _load(relative: str) -> Any:
    return yaml.safe_load((_ROOT / relative).read_text(encoding="utf-8"))


def _review_steps() -> list[dict[str, Any]]:
    workflow = _load(".github/workflows/hostile-reviewer.yml")
    steps: list[dict[str, Any]] = workflow["jobs"]["hostile-review"]["steps"]
    return steps


def test_every_standing_rule_is_mandatory_and_the_overlay_rule_is_listed() -> None:
    rules = _load(_RULES)["rules"]

    assert "deployment-facts-in-overlays" in {rule["id"] for rule in rules}
    assert all(rule["mandatory"] is True for rule in rules)


def test_review_is_gated_on_the_base_branch_rules() -> None:
    (review,) = [step for step in _review_steps() if step.get("id") == "review"]

    for argument in (
        "--gated",
        f"--rules-file {_RULES}",
        '--rules-base-ref "$BASE_SHA"',
        '--rules-head-ref "$HEAD_SHA"',
        '--rules-repo-dir "$GITHUB_WORKSPACE"',
    ):
        assert argument in review["run"]


def test_job_fails_on_a_bad_rules_file_before_any_voter_is_called() -> None:
    steps = _review_steps()
    names = [step.get("name", "") for step in steps]
    check = next(i for i, name in enumerate(names) if "standing rules file" in name)
    preflight = next(i for i, step in enumerate(steps) if step.get("id") == "preflight")

    assert check < preflight
    assert "validate-rules" in steps[check]["run"]
    assert _RULES in steps[check]["run"]
    assert "continue-on-error" not in steps[check]
    assert "if" not in steps[check]


def test_hook_covers_the_rules_file_and_ci_runs_that_hook() -> None:
    hooks = {
        hook["id"]: hook
        for repo in _load(".pre-commit-config.yaml")["repos"]
        for hook in repo["hooks"]
    }
    hook = hooks[_HOOK_ID]
    ci_steps = _load(".github/workflows/ci.yml")["jobs"]["lint-group-5"]["steps"]
    (step,) = [s for s in ci_steps if _HOOK_ID in s.get("run", "")]

    # contracts/OMN-20785.yaml runs this entry at these pins without pre-commit.
    assert hook["entry"] == (
        "python -m omniintelligence.review_pairing.cli_review validate-rules --rules-file"
    )
    assert hook["additional_dependencies"] == [
        "omninode-intelligence==0.25.7",
        "tiktoken>=0.7.0",
    ]
    assert hook["files"] == r"^\.onex/review/standing_rules\.yaml$"
    assert f"rules={_RULES}" in step["run"]
    assert '[ ! -f "$rules" ]' in step["run"]
    assert "continue-on-error" not in step
    assert "if" not in step
