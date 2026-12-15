# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scheduled workflow that fails three runs in a row, or a worker unit that restarts three times in an hour, alarms once (OMN-26483).

The lab placement workflow failed every run for days with its alarm line only on the tick's stderr, and its worker unit
restarted 1,211 times with no alarm that reached a person.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.nodes.node_failure_alarm_router_effect.handler import (
    HandlerFailureAlarmRouter,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelFailureAlarmRequest,
)
from omnimarket.nodes.node_failure_alarm_router_effect.rules import load_rules
from tests.nodes.node_failure_alarm_router_effect.helpers import (
    NOW,
    ORCHESTRATOR,
    FakePorts,
    base_rows,
)

pytestmark = pytest.mark.unit

JOB = "test-fill-workflow"
UNIT = "test-worker.service"
ERROR = "refused 371 passes in a row source=pool-snapshot"


def _stamp(minutes_ago: int) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(minutes_ago: int, status: str = "Failed", job: str = JOB) -> str:
    return json.dumps(
        {
            "job": job,
            "status": status,
            "close_time": _stamp(minutes_ago),
            "error": ERROR if status == "Failed" else "",
        }
    )


def _restart(minutes_ago: int, unit: str = UNIT, counter: int = 1) -> str:
    return json.dumps(
        {
            "unit": unit,
            "at": _stamp(minutes_ago),
            "message": f"Scheduled restart job, restart counter is at {counter}.",
        }
    )


def _boom(minutes_ago: int, unit: str = UNIT) -> str:
    return json.dumps(
        {
            "unit": unit,
            "at": _stamp(minutes_ago),
            "message": "Traceback\nValueError: boom",
            "priority": 3,
        }
    )


def _fire(ports: FakePorts):
    return HandlerFailureAlarmRouter(ports=ports).handle(
        ModelFailureAlarmRequest(now=NOW)
    )


def _msgs(ports: FakePorts) -> list[str]:
    return [row for _, rows in ports.appends for row in rows if " | MSG | " in row]


def _alarm_statuses(ports: FakePorts) -> list[str]:
    return [
        row
        for _, rows in ports.appends
        for row in rows
        if "alarm=failure-cause " in row
    ]


def test_job_failure_three_runs_in_a_row_alarm_once_as_a_blocker() -> None:
    ports = FakePorts(
        base_rows(), job_runs=[_run(50), _run(30), _run(10)], unit_journal=[]
    )
    first = _fire(ports)
    second = _fire(ports)
    assert [a.cause for a in first.alarms] == [f"job-failure:{JOB}"]
    assert second.alarms == ()
    assert len(_alarm_statuses(ports)) == 1
    msgs = _msgs(ports)
    assert len(msgs) == 1
    row = parse_row(msgs[0])
    assert row is not None
    assert row.value("to") == ORCHESTRATOR
    assert "BLOCKER" in msgs[0]
    assert JOB in msgs[0]
    assert "3 failed runs in a row" in msgs[0]
    assert ERROR in msgs[0]
    assert len(ports.pushed) == 1


def test_job_failure_a_fourth_failed_run_writes_nothing_more() -> None:
    ports = FakePorts(
        base_rows(), job_runs=[_run(50), _run(30), _run(10)], unit_journal=[]
    )
    _fire(ports)
    ports.job_runs = [_run(50), _run(30), _run(10), _run(1)]
    again = _fire(ports)
    assert again.alarms == ()
    assert len(_msgs(ports)) == 1


def test_job_failure_two_failed_runs_or_a_broken_streak_do_not_alarm() -> None:
    two = FakePorts(base_rows(), job_runs=[_run(30), _run(10)], unit_journal=[])
    assert _fire(two).alarms == ()
    broken = FakePorts(
        base_rows(),
        job_runs=[
            _run(50),
            _run(40),
            _run(30, "Completed"),
            _run(20),
            _run(10),
        ],
        unit_journal=[],
    )
    assert _fire(broken).alarms == ()


def test_job_failure_recovery_writes_one_resolved_row_and_one_message() -> None:
    ports = FakePorts(
        base_rows(), job_runs=[_run(50), _run(30), _run(10)], unit_journal=[]
    )
    _fire(ports)
    ports.job_runs = [_run(50), _run(30), _run(10), _run(5, "Completed")]
    recovered = _fire(ports)
    later = _fire(ports)
    assert [r.cause for r in recovered.resolved] == [f"job-failure:{JOB}"]
    assert recovered.resolved[0].lasted_minutes == 45
    assert later.resolved == ()
    msgs = _msgs(ports)
    assert len(msgs) == 2
    assert msgs[1].count("RECOVERED") == 1
    assert JOB in msgs[1]
    assert "45 minutes" in msgs[1]


def test_unit_restart_three_restarts_in_an_hour_alarm_with_the_error_line() -> None:
    ports = FakePorts(
        base_rows(),
        job_runs=[],
        unit_journal=[_boom(41), _restart(40), _restart(25), _restart(10)],
    )
    result = _fire(ports)
    assert [a.cause for a in result.alarms] == [f"unit-restart-loop:{UNIT}"]
    msgs = _msgs(ports)
    assert len(msgs) == 1
    assert "BLOCKER" in msgs[0]
    assert UNIT in msgs[0]
    assert "3 restarts in 60 minutes" in msgs[0]
    assert "ValueError: boom" in msgs[0]
    assert _fire(ports).alarms == ()


def test_unit_restart_two_restarts_or_three_spread_over_hours_do_not_alarm() -> None:
    two = FakePorts(base_rows(), job_runs=[], unit_journal=[_restart(40), _restart(10)])
    assert _fire(two).alarms == ()
    spread = FakePorts(
        base_rows(),
        job_runs=[],
        unit_journal=[_restart(170), _restart(100), _restart(10)],
    )
    assert _fire(spread).alarms == ()


def test_unit_restart_recovery_after_an_hour_with_no_restart() -> None:
    ports = FakePorts(
        base_rows(),
        job_runs=[],
        unit_journal=[_restart(40), _restart(25), _restart(10)],
    )
    _fire(ports)
    window = load_rules().job_failure.restart_window_minutes
    later = HandlerFailureAlarmRouter(ports=ports).handle(
        ModelFailureAlarmRequest(now=NOW + timedelta(minutes=window + 10))
    )
    assert [r.cause for r in later.resolved] == [f"unit-restart-loop:{UNIT}"]
    assert "RECOVERED" in _msgs(ports)[1]


def test_job_failure_unreadable_or_unconfigured_source_is_a_named_gap() -> None:
    broken = FakePorts(
        base_rows(), job_runs_error=RuntimeError("temporal cli exited 1")
    )
    result = _fire(broken)
    reasons = [g.reason for g in result.gaps if g.failure_class == "job-failure"]
    assert any("unreadable: temporal cli exited 1" in r for r in reasons)
    unconfigured = _fire(FakePorts(base_rows(), jobs_configured=False))
    assert any(
        "no scheduled workflow runs source is configured" in g.reason
        for g in unconfigured.gaps
    )
