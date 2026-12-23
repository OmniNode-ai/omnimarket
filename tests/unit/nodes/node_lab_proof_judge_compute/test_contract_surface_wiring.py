# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118: the contract-surface command runs at pre-commit and in the PR's CI."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
COMMAND = "omnimarket.nodes.node_lab_proof_judge_compute contract-surface"


def test_pre_commit_hook_runs_the_command_over_touched_node_files() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        h
        for r in config["repos"]
        for h in r["hooks"]
        if h["id"] == "contract-lab-surface"
    ]
    assert len(hooks) == 1
    hook = hooks[0]
    assert COMMAND in hook["entry"]
    assert hook["pass_filenames"] is True
    assert hook["files"] == "^src/omnimarket/nodes/[^/]+/"


def test_ci_runs_the_same_command_over_the_changed_nodes() -> None:
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "Contract lab surface gate (changed nodes)" in text
    assert f"{COMMAND} --changed-since" in text
