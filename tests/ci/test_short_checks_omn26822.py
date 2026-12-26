# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26822: the short checks share one job and each keeps its name and its verdict.

The jobs listing gives one row per job. CI Summary's own jq adds a row per step of the
Short Checks job, so the gate reads the rows it read when each check was a job. These tests
run that jq and the real gate over a listing with one planted verdict at a time.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_PENDING,
    EXIT_SUCCESS,
    SELF_JOB_NAME,
    SKIPPABLE_GATE_JOBS,
    STRICT_GATE_JOBS,
    evaluate,
)

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))[
    "jobs"
]
SHARED = JOBS["short-checks"]
# The id and the name each check had as a job of its own.
CHECKS = {
    "topic-enum-drift": "Topic Enum Drift Check",
    "topic-drift-check": "Topic Drift Check",
    "merge-reason-code-gate": "Merge Reason-Code Gate",
    "shape-gate-independence": "Shape-Gate Independence (OMN-20298)",
    "workflow-module-refs": "Workflow Module Resolution",
    "sprint-closer-temporal-wired": "Sprint Closer Temporal Wiring",
    "no-noncanonical-lifecycle-classes": "no-noncanonical-lifecycle-classes",
    "release-identity-gate": "Release Identity Gate",
    "aislop-sweep": "Aislop Sweep (strict, PR diff)",
    "contract-sweep-gate": "Contract Sweep Gate",
    "lab-rollout-samples": "Lab Rollout Samples (OMN-27589)",
    "internal-release-path-guard": "Internal Release Path Guard (OMN-19998)",
    "byok-customer-chooses-model": "BYOK Customer Chooses Model (OMN-20844)",
    "overlay-root-read-ratchet": "Overlay Root Read Ratchet (OMN-27463)",
    "local-file-bus-read-scan": "Local File Bus Read Scan (OMN-26316)",
    "effect-bypass-ratchet": "Effect Bypass Ratchet (OMN-24432)",
    "bus-model-seam-gate": "Bus Model Seam Gate (OMN-23995)",
    "compliance-sweep": "Compliance Sweep",
    "topic-naming-lint": "Topic Naming Lint",
}
NAMES = sorted(CHECKS.values())


def _step(job: dict[str, Any], prefix: str) -> dict[str, Any]:
    found: dict[str, Any] = next(
        s for s in job["steps"] if str(s.get("name", "")).startswith(prefix)
    )
    return found


def _jq(program: str, value: object, *args: str) -> Any:
    done = subprocess.run(
        ["jq", "-r", *args, program],
        input=json.dumps(value),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout


def _row(name: str, conclusion: str | None = "success") -> dict[str, Any]:
    return {
        "name": name,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "run_attempt": 1,
        "started_at": "2026-12-25T00:00:00Z",
        "completed_at": "2026-12-25T00:01:00Z",
    }


def _verdict(
    planted: dict[str, str | None], *, absent: str | None = None
) -> tuple[int, str]:
    """The gate's answer when the Short Checks steps concluded as planted."""
    names = ["Set up job", *(str(s["name"]) for s in SHARED["steps"]), "Complete job"]
    steps = [_row(n, planted.get(n, "success")) for n in names if n != absent]
    bad = [
        s["conclusion"] for s in steps if s["conclusion"] in ("failure", "cancelled")
    ]
    shared = {
        **_row("Short Checks", bad[0] if bad else "success"),
        "steps": steps,
    }
    moved = set(NAMES)
    listing = [
        *(_row(n) for n in STRICT_GATE_JOBS if n not in moved),
        *(_row(n) for n in SKIPPABLE_GATE_JOBS),
        _row("Tests (Split 1/1)"),
        _row(SELF_JOB_NAME, None),
        shared,
    ]
    program = _step(JOBS["ci-summary"], "Poll run jobs")["env"]["SHORT_CHECKS_JQ"]
    return evaluate(json.loads(_jq(program, listing)))


def test_every_check_is_one_step_with_its_old_id_and_name() -> None:
    steps = {
        s["id"]: s["name"]
        for s in SHARED["steps"]
        if s.get("id") not in (None, "setup", "report")
    }
    assert steps == CHECKS
    assert not set(CHECKS) & set(JOBS)


@pytest.mark.parametrize("check_id", sorted(CHECKS))
def test_a_check_runs_whatever_the_others_did_and_hides_nothing(check_id: str) -> None:
    step = next(s for s in SHARED["steps"] if s.get("id") == check_id)
    assert step["if"] == "${{ !cancelled() && steps.setup.outcome == 'success' }}"
    assert "continue-on-error" not in step
    assert "|| true" not in step["run"].replace(
        'git fetch --quiet origin "${BASE}" || true', ""
    )


def test_the_shared_job_waits_for_nothing_and_hides_nothing() -> None:
    assert "needs" not in SHARED
    assert "continue-on-error" not in SHARED
    assert SHARED["if"] == "${{ !github.event.pull_request.draft }}"


def test_all_green_steps_pass() -> None:
    code, report = _verdict({})
    assert code == EXIT_SUCCESS, report


@pytest.mark.parametrize("name", NAMES)
def test_a_planted_red_check_fails_ci_summary_by_its_own_name(name: str) -> None:
    code, report = _verdict({name: "failure"})
    assert code == EXIT_FAILURE
    red = [line for line in report.splitlines() if "fail" in line.lower()]
    assert any(name in line for line in red), report


@pytest.mark.parametrize("name", sorted(set(NAMES) & set(STRICT_GATE_JOBS)))
@pytest.mark.parametrize("conclusion", ["skipped", "cancelled"])
def test_a_check_that_did_not_run_fails_ci_summary(name: str, conclusion: str) -> None:
    code, _ = _verdict({name: conclusion})
    assert code == EXIT_FAILURE


@pytest.mark.parametrize("name", sorted(set(NAMES) & set(STRICT_GATE_JOBS)))
def test_a_check_with_no_step_never_passes(name: str) -> None:
    code, report = _verdict({}, absent=name)
    assert code == EXIT_PENDING
    assert name in report


def test_an_environment_that_does_not_come_up_fails_every_check() -> None:
    planted: dict[str, str | None] = dict.fromkeys(NAMES, "skipped")
    code, report = _verdict({**planted, "Install dependencies": "failure"})
    assert code == EXIT_FAILURE
    assert all(name in report for name in set(NAMES) & set(STRICT_GATE_JOBS))


def test_the_report_writes_one_line_per_check_with_its_own_result(
    tmp_path: Path,
) -> None:
    step = _step(SHARED, "Report each check")
    listed = subprocess.run(
        ["uv", "run", "python", "-c", step["env"]["CHECKS_PY"]],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )
    checks = json.loads(listed.stdout)
    assert dict(checks) == CHECKS
    steps = {check_id: {"outcome": "success"} for check_id in CHECKS}
    steps["topic-drift-check"] = {"outcome": "failure"}
    del steps["compliance-sweep"]
    args = ["--argjson", "steps", json.dumps(steps), "--arg", "repository", "R_1"]
    args += [
        "--arg",
        "head",
        "a" * 40,
        "--arg",
        "url",
        "https://example.invalid/runs/1",
    ]
    mutation = _jq(step["env"]["REPORT_JQ"], checks, *args)
    assert mutation.count("createCheckRun(") == len(CHECKS)
    for check_id, name in CHECKS.items():
        wanted = {"topic-drift-check": "FAILURE", "compliance-sweep": "CANCELLED"}.get(
            check_id, "SUCCESS"
        )
        assert (
            f"name: {json.dumps(name)}, status: COMPLETED, conclusion: {wanted}"
            in mutation
        )
