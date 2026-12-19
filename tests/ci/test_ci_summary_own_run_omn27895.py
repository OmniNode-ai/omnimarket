# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""CI Summary never counts its own run as the replacement in flight (OMN-27895).

Recorded case: omnimarket#8199 (a release change). CI Summary job 155200975307
started 14:22Z, polled to its 90-minute deadline and failed at 15:53Z although
the summary it printed said SUCCESS. A CI run at 13:09Z on the same head had
been cancelled before its matrix expanded and left two cancelled rows with
unfilled names::

    Tests (Split ${{ matrix.split }}/${{ needs.detect-changes.outputs.split_count }})
    TUI Pilot (OMN-27617) (Split ${{ matrix.group }}/${{ strategy.job-total }})

``replacement_run_in_flight`` counted any newer, unfinished run of the same
workflow as the replacement. CI Summary's own run is that newer run, so both
rows stayed PENDING for the whole deadline.

The fixture keeps the recorded names, times, event, job id and verdict shape.
The run ids, workflow id and the other job ids are stand-ins: the original
payloads were not retained.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from scripts.ci import ci_summary_gate as gate
from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_PENDING,
    EXIT_SUCCESS,
    CheckRunState,
    evaluate_external_sweep,
    replacement_run_in_flight,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures/omn27895_own_run/mkt8199_cancelled_placeholders.json"
)
TESTS_TEMPLATE = (
    "Tests (Split ${{ matrix.split }}/${{ needs.detect-changes.outputs.split_count }})"
)
TUI_TEMPLATE = (
    "TUI Pilot (OMN-27617) (Split ${{ matrix.group }}/${{ strategy.job-total }})"
)


def _case() -> tuple[list[dict[str, object]], list[dict[str, object]], datetime, int]:
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    now = datetime.fromisoformat(doc["at"].replace("Z", "+00:00"))
    return (
        copy.deepcopy(doc["check_runs"]),
        copy.deepcopy(doc["workflow_runs"]),
        now,
        int(doc["own_run_id"]),
    )


def _sweep(
    rows: list[dict[str, object]],
    runs: list[dict[str, object]],
    now: datetime,
    own: int,
    *,
    own_runs: bool = True,
) -> tuple[int, str]:
    return evaluate_external_sweep(
        rows,
        workflow_runs=runs,
        now=now,
        own_run_ids=frozenset({own}) if own_runs else frozenset(),
    )


def _state(run_id: int, completed_at: str = "2026-12-18T13:09:41Z") -> CheckRunState:
    return CheckRunState(
        name="Unregistered Gate",
        status="completed",
        conclusion="cancelled",
        started_at="2026-12-18T13:09:41Z",
        id=1,
        completed_at=completed_at,
        workflow_run_id=run_id,
    )


def test_the_recorded_case_replays_to_success_not_a_deadline_wait() -> None:
    """Before the fix this read PENDING on every poll until the deadline."""
    rows, runs, now, own = _case()
    code, report = _sweep(rows, runs, now, own)
    assert code == EXIT_SUCCESS, report
    assert "awaiting an automatic replacement" not in report
    assert "external sweep failures" not in report


def test_the_gates_own_run_is_never_the_replacement_in_flight() -> None:
    _rows, runs, _now, own = _case()
    old = next(r["id"] for r in runs if r["id"] != own)
    state = _state(int(str(old)))
    assert replacement_run_in_flight(state, runs)
    assert not replacement_run_in_flight(state, runs, own_run_ids=frozenset({own}))


def test_another_newer_run_still_holds_when_the_own_run_is_excluded() -> None:
    """A re-trigger that is not the gate's own run is still a replacement."""
    _rows, runs, _now, own = _case()
    old = int(str(next(r["id"] for r in runs if r["id"] != own)))
    other = {**next(r for r in runs if r["id"] == own), "id": own + 5}
    assert replacement_run_in_flight(
        _state(old), [*runs, other], own_run_ids=frozenset({own})
    )


def test_a_row_of_the_gates_own_run_is_not_held_by_its_own_new_attempt() -> None:
    _rows, runs, _now, own = _case()
    own_run = next(r for r in runs if r["id"] == own)
    own_run["run_started_at"] = "2026-12-18T14:30:00Z"
    state = _state(own, completed_at="2026-12-18T14:25:00Z")
    assert replacement_run_in_flight(state, runs)
    assert not replacement_run_in_flight(state, runs, own_run_ids=frozenset({own}))


class TestUnexpandedMatrixTemplateRowOmn27895:
    """The own run alone no longer holds a row: the template rows need their own rule."""

    def test_replaced_once_the_expanded_jobs_passed(self) -> None:
        rows, runs, now, own = _case()
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_SUCCESS, report
        assert TESTS_TEMPLATE in report
        assert TUI_TEMPLATE in report
        assert "replaced by expanded jobs" in report

    def test_still_held_while_an_expanded_job_runs(self) -> None:
        rows, runs, now, own = _case()
        running = next(r for r in rows if r["name"] == "Tests (Split 2/4)")
        running.update(status="in_progress", conclusion=None, completed_at=None)
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_PENDING, report
        assert "external sweep failures" not in report

    def test_fails_when_an_expanded_job_failed(self) -> None:
        rows, runs, now, own = _case()
        bad = next(r for r in rows if r["name"] == "Tests (Split 3/4)")
        bad["conclusion"] = "failure"
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert TESTS_TEMPLATE in report
        assert "cancelled_without_replacement" in report

    def test_fails_when_no_expanded_job_exists(self) -> None:
        rows, runs, now, own = _case()
        rows = [
            r
            for r in rows
            if not str(r["name"]).startswith("Tests (Split ")
            or r["name"] == TESTS_TEMPLATE
        ]
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert TESTS_TEMPLATE in report
        assert "cancelled_without_replacement" in report

    def test_fails_when_the_expanded_jobs_belong_to_another_workflow(self) -> None:
        rows, runs, now, own = _case()
        other_run = {**next(r for r in runs if r["id"] == own), "workflow_id": 7}
        other_run.update(status="completed")
        runs = [r for r in runs if r["id"] != own] + [other_run]
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert "cancelled_without_replacement" in report

    def test_fails_closed_without_the_head_workflow_run_index(self) -> None:
        rows, _runs, now, own = _case()
        code, report = evaluate_external_sweep(
            rows, workflow_runs=None, now=now, own_run_ids=frozenset({own})
        )
        assert code == EXIT_FAILURE, report

    def test_a_template_row_that_is_not_cancelled_is_not_replaced(self) -> None:
        rows, runs, now, own = _case()
        template = next(r for r in rows if r["name"] == TESTS_TEMPLATE)
        template["conclusion"] = "failure"
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert f"{TESTS_TEMPLATE} (failure)" in report


class TestARealCancelledJobWithNoReplacementStillFailsOmn27895:
    def test_a_named_cancelled_job_fails_with_only_the_own_run_newer(self) -> None:
        rows, runs, now, own = _case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        rows.append(
            {
                "id": 155100000099,
                "name": "Unregistered Gate",
                "status": "completed",
                "conclusion": "cancelled",
                "started_at": "2026-12-18T13:09:41Z",
                "completed_at": "2026-12-18T13:09:41Z",
                "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
            }
        )
        code, report = _sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert "Unregistered Gate (cancelled_without_replacement" in report

    def test_the_same_job_was_held_before_the_fix_by_the_own_run(self) -> None:
        rows, runs, now, own = _case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        rows.append(
            {
                "id": 155100000099,
                "name": "Unregistered Gate",
                "status": "completed",
                "conclusion": "cancelled",
                "started_at": "2026-12-18T13:09:41Z",
                "completed_at": "2026-12-18T13:09:41Z",
                "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
            }
        )
        # Without the own-run exclusion the poller's own run reads as the replacement.
        code, _report = _sweep(rows, runs, now, own, own_runs=False)
        assert code in {EXIT_PENDING, EXIT_FAILURE}


class TestWiredIntoTheProductionPollerOmn27895:
    """``main`` passes ``--current-run-id`` through to the replacement check."""

    @staticmethod
    def _run_main(tmp_path: Path, own_flag: bool, *, real_cancelled: bool) -> int:
        rows, runs, _now, own = _case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        if real_cancelled:
            rows.append(
                {
                    "id": 155100000099,
                    "name": "Unregistered Gate",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "started_at": "2026-12-18T13:09:41Z",
                    "completed_at": "2026-12-18T13:09:41Z",
                    "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
                }
            )
        # ``main`` reads the wall clock, which is hours past the recorded 13:09Z.
        jobs: list[dict[str, object]] = [
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
            for name in (*gate.STRICT_GATE_JOBS, *gate.SKIPPABLE_GATE_JOBS)
        ]
        jobs.append(
            {
                "name": "Tests (Split 1/4)",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
        )
        jobs.append(
            {
                "name": gate.SELF_JOB_NAME,
                "status": "in_progress",
                "conclusion": None,
                "run_attempt": 1,
            }
        )
        external = [
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-12-18T14:00:00Z",
            }
            for name in gate.EXPECTED_EXTERNAL_CONTEXTS
        ]
        files: dict[str, object] = {
            "jobs.json": jobs,
            "check_runs.json": {"check_runs": [*external, *rows]},
            "head.json": runs,
        }
        for name, payload in files.items():
            (tmp_path / name).write_text(json.dumps(payload), encoding="utf-8")
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--head-workflow-runs-file",
            str(tmp_path / "head.json"),
            "--event",
            "pull_request",
        ]
        if own_flag:
            args += ["--current-run-id", str(own)]
        return gate.main(args)

    def test_the_recorded_case_passes_with_the_current_run_id(
        self, tmp_path: Path
    ) -> None:
        assert (
            self._run_main(tmp_path, own_flag=True, real_cancelled=False)
            == EXIT_SUCCESS
        )

    def test_a_real_cancelled_job_fails_with_the_current_run_id(
        self, tmp_path: Path
    ) -> None:
        assert (
            self._run_main(tmp_path, own_flag=True, real_cancelled=True) == EXIT_FAILURE
        )

    def test_a_real_cancelled_job_is_held_by_the_own_run_without_the_flag(
        self, tmp_path: Path
    ) -> None:
        """The flag is what stops the own run counting: this is the old behaviour."""
        assert (
            self._run_main(tmp_path, own_flag=False, real_cancelled=True)
            == EXIT_PENDING
        )
