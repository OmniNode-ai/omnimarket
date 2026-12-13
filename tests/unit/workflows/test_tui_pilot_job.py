# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The TUI pilot tests run in their own required job, off the 20 Tests shards."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CI = ROOT / ".github" / "workflows" / "ci.yml"
RULES = ROOT / "scripts" / "ci" / "ci_summary_rules.json"
pytestmark = pytest.mark.unit


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _runs(job: str) -> list[str]:
    return [str(step.get("run", "")) for step in _jobs()[job]["steps"]]


def test_the_shards_deselect_tui_pilot() -> None:
    pytest_runs = [r for r in _runs("test") if "uv run pytest" in r]
    assert len(pytest_runs) == 2
    for run in pytest_runs:
        assert 'not release_proof and not tui_pilot"' in run


def test_the_pilot_job_selects_tui_pilot_with_few_workers() -> None:
    job = _jobs()["tui-pilot-tests"]
    assert job["name"] == "TUI Pilot Tests"
    run = next(r for r in _runs("tui-pilot-tests") if "pytest" in r)
    assert '-m "tui_pilot' in run
    assert "-n 2" in run
    assert "--reruns" not in run


def test_the_pilot_job_is_a_gate_of_ci_summary() -> None:
    rules = json.loads(RULES.read_text(encoding="utf-8"))["rules"]
    names = {
        entry["name"]
        for table in rules.values()
        for entry in table.get("entries", [])
        if isinstance(entry, dict)
    }
    assert "TUI Pilot Tests" in names
