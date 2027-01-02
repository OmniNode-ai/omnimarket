# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate test: the Temporal sprint closer stays wired into the worker unit (OMN-25487).

RULING 2026-12-04T23:25:03Z: the Temporal closer replaces the ticket closer. The gate
``omnimarket.validation.checker_sprint_closer_temporal_wired`` fails when the worker unit contract
stops serving the closer's task queue, when the closer's module is gone, or when its CLI
loses the worker/schedule/seen-running verbs the schedule and the signal run depend on.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.validation.checker_sprint_closer_temporal_wired import find_violations
from scripts.ci.ci_summary_gate import STRICT_GATE_JOBS
from tests.ci.lint_jobs import check_job

REPO = Path(__file__).resolve().parents[4]
UNITS = "src/omnimarket/nodes/node_temporal_health_alarm_effect/contract.yaml"
CLI = "src/omnimarket/nodes/node_sprint_closer_effect/runtime_sprint_closer.py"

pytestmark = pytest.mark.unit


def _copy(tmp_path: Path) -> Path:
    for rel in (
        UNITS,
        CLI,
        "src/omnimarket/nodes/node_sprint_closer_effect/__init__.py",
    ):
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, dest)
    return tmp_path


def test_repo_passes() -> None:
    assert find_violations(REPO) == []


def test_missing_worker_entry_fails(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / UNITS
    data: dict[str, Any] = yaml.safe_load(path.read_text())
    data["worker"]["also_serves"] = [
        e for e in data["worker"]["also_serves"] if e["name"] != "sprint-closer"
    ]
    path.write_text(yaml.safe_dump(data))
    assert any("sprint-closer" in v for v in find_violations(root))


def test_wrong_task_queue_fails(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / UNITS
    data: dict[str, Any] = yaml.safe_load(path.read_text())
    for e in data["worker"]["also_serves"]:
        if e["name"] == "sprint-closer":
            e["task_queue"] = "somewhere-else"
    path.write_text(yaml.safe_dump(data))
    assert any("task_queue" in v for v in find_violations(root))


def test_lost_cli_verb_fails(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / CLI
    text = path.read_text()
    planted = text.replace('"seen-running",', "")
    assert planted != text, "the verb was not found, so nothing was planted"
    path.write_text(planted)
    assert any("seen-running" in v for v in find_violations(root))


def test_deleted_module_fails(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "src/omnimarket/nodes/node_sprint_closer_effect/__init__.py").unlink()
    assert any("module" in v for v in find_violations(root))


class TestGateWiring:
    def _ci(self) -> dict[str, Any]:
        data: dict[str, Any] = yaml.safe_load(
            (REPO / ".github/workflows/ci.yml").read_text()
        )
        return data

    def test_precommit_hook_present(self) -> None:
        cfg = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text())
        ids = {
            h["id"]
            for r in cfg["repos"]
            if r.get("repo") == "local"
            for h in r["hooks"]
        }
        assert "sprint-closer-temporal-wired" in ids

    def test_ci_job_runs_checker_and_is_strict(self) -> None:
        job = check_job(self._ci(), "sprint-closer-temporal-wired")
        runs = " ".join(s.get("run", "") for s in job["steps"])
        assert "omnimarket.validation.checker_sprint_closer_temporal_wired" in runs
        assert job["name"] in STRICT_GATE_JOBS
