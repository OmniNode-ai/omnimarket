# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20686: a required check-run queued 30 minutes is named, with the runner group that refuses it.

Evidence: a required job on a runner label sat queued three hours with the label's runners online and
idle, because their runner group did not list the repository. ``stuck_check_suites`` skipped every
queued suite that owns a required check-run, so the one case that blocks a merge got no named cause.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from omnimarket.nodes.node_ci_state_verdict_compute.handlers.handler_ci_state_verdict import (
    HandlerCiStateVerdict,
    stuck_check_suites,
)
from omnimarket.nodes.node_ci_state_verdict_compute.models.model_ci_state_verdict import (
    ModelCiStateCheckRun,
    ModelCiStateCheckSuite,
    ModelCiStateVerdictRequest,
)

pytestmark = pytest.mark.unit

NOW = dt.datetime(2026, 10, 9, 12, 0, 0, tzinfo=dt.UTC)
REPO = "example-org/example-repo"


def _stamp(minutes_ago: int) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _queued_required(
    minutes_ago: int,
) -> tuple[ModelCiStateCheckRun, ModelCiStateCheckSuite]:
    run = ModelCiStateCheckRun(
        id=1,
        name="Verify",
        status="queued",
        started_at=_stamp(minutes_ago),
        suite=9,
    )
    suite = ModelCiStateCheckSuite(
        id=9, app="github-actions", status="queued", created_at=_stamp(minutes_ago)
    )
    return run, suite


def test_a_required_check_run_queued_45_minutes_is_a_stuck_suite() -> None:
    run, suite = _queued_required(45)
    assert stuck_check_suites([suite], [run], {"Verify": "ruleset"}, NOW) == [suite]


def test_a_required_check_run_queued_10_minutes_is_not_stuck_yet() -> None:
    run, suite = _queued_required(10)
    assert stuck_check_suites([suite], [run], {"Verify": "ruleset"}, NOW) == []


def test_a_suite_that_owns_no_required_check_run_keeps_the_one_hour_rule() -> None:
    other = ModelCiStateCheckSuite(
        id=10, app="codecov", status="queued", created_at=_stamp(45)
    )
    assert stuck_check_suites([other], [], {"Verify": "ruleset"}, NOW) == []
    late = other.model_copy(update={"created_at": _stamp(61)})
    assert stuck_check_suites([late], [], {"Verify": "ruleset"}, NOW) == [late]


def _runner(
    rid: int,
    name: str,
    *,
    busy: bool = False,
    status: str = "online",
    label: str = "verify-pool",
) -> dict[str, Any]:
    return {
        "id": rid,
        "name": name,
        "status": status,
        "busy": busy,
        "labels": ["self-hosted", label],
    }


def _request(
    *, minutes_ago: int, runners: list[dict[str, Any]], groups: list[dict[str, Any]]
) -> ModelCiStateVerdictRequest:
    run, _ = _queued_required(minutes_ago)
    return ModelCiStateVerdictRequest.model_validate(
        {
            "operation": "live",
            "full": REPO,
            "number": "42",
            "now": NOW.isoformat(),
            "live_flag": True,
            "pr": {
                "headRefOid": "0" * 40,
                "isDraft": False,
                "baseRefName": "dev",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "BLOCKED",
                "autoMergeRequest": None,
                "state": "OPEN",
                "labels": [],
            },
            "required": {"Verify": "ruleset"},
            "check_runs": [run.model_dump()],
            "check_runs_total": 1,
            "job_runs_on": [{"check_run_name": "Verify", "labels": ["verify-pool"]}],
            "runners": runners,
            "runner_groups": groups,
            "runner_eligibility_read": True,
        }
    )


def _lines(request: ModelCiStateVerdictRequest) -> list[str]:
    return HandlerCiStateVerdict().handle(request).stdout_lines


def test_idle_runners_in_a_group_that_omits_the_repository_name_the_missing_repository() -> (
    None
):
    lines = _lines(
        _request(
            minutes_ago=45,
            runners=[
                _runner(1, "r-a"),
                _runner(2, "r-b"),
                _runner(3, "r-other", label="other"),
            ],
            groups=[
                {
                    "id": 7,
                    "name": "verify-group",
                    "runner_ids": [1, 2],
                    "repositories": ["example-org/elsewhere"],
                }
            ],
        )
    )
    (line,) = [x for x in lines if "QUEUED_NO_ELIGIBLE_RUNNER" in x]
    assert "labels=verify-pool" in line
    assert "online=2 idle=2" in line
    assert "group=7 (verify-group)" in line
    assert f"missing_repository={REPO}" in line


def test_busy_runners_in_an_admitting_group_are_a_wait_not_a_group_refusal() -> None:
    lines = _lines(
        _request(
            minutes_ago=45,
            runners=[_runner(1, "r-a", busy=True)],
            groups=[
                {
                    "id": 7,
                    "name": "verify-group",
                    "runner_ids": [1],
                    "repositories": [REPO],
                }
            ],
        )
    )
    assert any("QUEUED_RUNNER_BUSY" in x and "online=1 idle=0" in x for x in lines)
    assert not any("QUEUED_NO_ELIGIBLE_RUNNER" in x for x in lines)


def test_a_check_run_queued_under_30_minutes_is_named_nothing() -> None:
    lines = _lines(
        _request(
            minutes_ago=20,
            runners=[_runner(1, "r-a")],
            groups=[{"id": 7, "name": "g", "runner_ids": [1], "repositories": []}],
        )
    )
    assert not any("QUEUED_" in x for x in lines)


def test_the_first_answer_names_the_queued_contexts_so_the_caller_reads_the_runners() -> (
    None
):
    request = _request(minutes_ago=45, runners=[], groups=[])
    first = HandlerCiStateVerdict().handle(
        request.model_copy(update={"runner_eligibility_read": False})
    )
    assert first.queued_contexts == ["Verify"]
    assert not any("QUEUED_" in x for x in first.stdout_lines)
