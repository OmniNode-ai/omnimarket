# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live read of open pull requests runs every night and blocks no merge (OMN-28405).

The answer of live GitHub changes with what is open in a repository, so a merge-blocking check
that holds it fails changes that have nothing to do with it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_LIVE = "tests/integration/node_merge_sweep_compute/test_pr_graphql_live.py"


def test_live_read_is_outside_the_blocking_selection() -> None:
    """The blocking check picks ``integration and not kafka``."""
    tree = ast.parse((_ROOT / _LIVE).read_text(encoding="utf-8"))
    marks = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
    }

    assert "integration" not in marks


def test_live_read_runs_every_night_with_a_token() -> None:
    nightly = yaml.safe_load(
        (_ROOT / ".github/workflows/nightly-full-suite.yml").read_text(encoding="utf-8")
    )
    steps = [
        step
        for job in nightly["jobs"].values()
        for step in job["steps"]
        if _LIVE in str(step.get("run", ""))
    ]

    assert len(steps) == 1
    assert "github.token" in steps[0]["env"]["GH_TOKEN"]
