# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An installed overlay with no job_runs_command still reads scheduled workflow runs (OMN-26483).

The live overlay names ledger_rows_command, alert_command and ledger_append_command and no job_runs_command, so every
fire read the scheduled-run source as "not configured" (a gap) and a job that failed run after run reached no alarm.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_failure_alarm_router_effect.handler import (
    CommandPorts,
    HandlerFailureAlarmRouter,
)
from omnimarket.nodes.node_failure_alarm_router_effect.job_failures import (
    parse_job_runs,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelFailureAlarmRequest,
)
from tests.nodes.node_failure_alarm_router_effect.helpers import (
    NOW,
    FakePorts,
    base_rows,
)

pytestmark = pytest.mark.unit

RECORDED = (
    Path(__file__).parents[2]
    / "fixtures"
    / "failure_alarm_router"
    / "temporal_workflow_list_failed_runs.jsonl"
)


def _fake_temporal(tmp_path: Path) -> Path:
    cli = tmp_path / "temporal"
    cli.write_text(
        f"#!/bin/sh\necho \"$@\" > '{tmp_path}/argv'\ncat '{RECORDED}'\n",
        encoding="utf-8",
    )
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    return cli


def test_unset_job_runs_command_reads_runs_through_the_temporal_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_temporal(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    lines = CommandPorts(ModelFailureAlarmRequest(alert_command="true")).read_job_runs()
    assert lines is not None
    runs = parse_job_runs(lines)
    assert [r.job for r in runs] == ["lab-fill"] * 3
    assert all(r.failed for r in runs)
    argv = (tmp_path / "argv").read_text(encoding="utf-8")
    assert "workflow list" in argv


def test_explicit_job_runs_command_wins_over_the_derived_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    request = ModelFailureAlarmRequest(
        alert_command="true", job_runs_command=f"cat {RECORDED}"
    )
    assert CommandPorts(request).read_job_runs() is not None


def test_recorded_failing_scheduled_job_raises_one_alarm_row_and_one_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_temporal(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    lines = CommandPorts(ModelFailureAlarmRequest(alert_command="true")).read_job_runs()
    ports = FakePorts(base_rows(), job_runs=lines, unit_journal=[])
    result = HandlerFailureAlarmRouter(ports=ports).handle(
        ModelFailureAlarmRequest(now=NOW)
    )
    assert [a.cause for a in result.alarms] == ["job-failure:lab-fill"]
    alarm_rows = [
        row
        for _, rows in ports.appends
        for row in rows
        if "alarm=failure-cause " in row
    ]
    assert len(alarm_rows) == 1
    assert any(
        " | MSG | " in row and "lab-fill" in row
        for _, rows in ports.appends
        for row in rows
    )
