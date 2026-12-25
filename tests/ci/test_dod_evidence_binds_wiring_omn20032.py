# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20032: the dod_evidence binds check runs in pre-commit and in the required lint job."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.ci.lint_jobs import lint_steps

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = "omnimarket.nodes.node_dod_evidence_binds_check_compute"
_HOOK_ID = "dod-evidence-binds-listed-criterion"


def test_pre_commit_hook_runs_the_check_only() -> None:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text("utf-8"))
    hooks = [h for r in config["repos"] for h in r["hooks"] if h["id"] == _HOOK_ID]
    assert len(hooks) == 1
    assert _SCRIPT in hooks[0]["entry"]
    assert "--base-ref" in hooks[0]["entry"]
    assert "pre-commit" in hooks[0]["stages"]
    assert "contracts/OMN-" in hooks[0]["files"]


def test_required_lint_job_runs_the_check_on_pull_requests() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text("utf-8"))
    steps = [s for s in lint_steps(workflow) if _SCRIPT in str(s.get("run", ""))]
    assert len(steps) == 1
    assert "--base-ref" in steps[0]["run"]
    assert steps[0].get("continue-on-error") is not True
