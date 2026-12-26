# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27865: CI Summary takes a machine only after the other ci.yml jobs ended.

The job used to carry no `needs`: it took a machine at the start of the run and
held it, polling, for a median of 59 minutes. It now lists every other job id in
`needs` and keeps `always()`. The list is compared with the file, so a job added
without being listed, or a listed id that does not exist, fails here.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GATE_JOBS,
    evaluate,
)

pytestmark = pytest.mark.unit

CI_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
SUMMARY = "ci-summary"


def _workflow() -> dict[str, Any]:
    loaded = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _problems(workflow: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(jobs CI Summary does not wait for, listed ids that are no other job)."""
    others = set(workflow["jobs"]) - {SUMMARY}
    listed = set(workflow["jobs"][SUMMARY].get("needs", []))
    return others - listed, listed - others


def test_ci_summary_needs_every_sibling_job() -> None:
    workflow = _workflow()
    assert _problems(workflow) == (set(), set())
    needs = workflow["jobs"][SUMMARY]["needs"]
    assert len(needs) == len(set(needs))


def test_ci_summary_needs_matches_job_set() -> None:
    workflow = copy.deepcopy(_workflow())
    workflow["jobs"]["zz-new"] = {"runs-on": "ubuntu-latest", "steps": []}
    workflow["jobs"][SUMMARY]["needs"] = [*workflow["jobs"][SUMMARY]["needs"], "ghost"]
    assert _problems(workflow) == ({"zz-new"}, {"ghost"})


def test_no_needed_job_waits_for_ci_summary() -> None:
    for job_id, job in _workflow()["jobs"].items():
        needs = job.get("needs", [])
        assert SUMMARY not in ([needs] if isinstance(needs, str) else needs), job_id


def test_ci_summary_runs_whatever_the_other_jobs_concluded() -> None:
    """Without `always()` a red needed job would skip the required context."""
    job = _workflow()["jobs"][SUMMARY]
    assert job["if"] == "always()"
    assert "continue-on-error" not in job
    assert job["name"] == "CI Summary"


@pytest.mark.parametrize("name", sorted(GATE_JOBS))
def test_a_planted_red_job_still_turns_ci_summary_red(name: str) -> None:
    rows: list[dict[str, object]] = [
        {"name": gate, "status": "completed", "conclusion": "success"}
        for gate in (*GATE_JOBS, "Tests (Split 1/1)")
    ]
    code, report = evaluate(rows)
    assert code == EXIT_SUCCESS, report
    for row in rows:
        if row["name"] == name:
            row["conclusion"] = "failure"
    code, report = evaluate(rows)
    assert code == EXIT_FAILURE, report
    assert name in report
