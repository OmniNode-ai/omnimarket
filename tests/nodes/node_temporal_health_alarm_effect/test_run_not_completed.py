# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A schedule whose two newest closed runs did not complete: one alarm row, then one recovery row.

Every case goes through the node's Temporal CLI reader with a fake runner and then the alarm handler, with the
contract's own settings, so it reads what the installed tick reads.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    HandlerTemporalHealthAlarm,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.temporal_cli_reader import (
    read_facts,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_health_alarm import (
    load_settings,
)

NOW = datetime(2026, 11, 16, 16, 0, 0, tzinfo=UTC)
SETTINGS = load_settings({})
CLOSER = "sprint-closer-every-2h"
PRUNE = "worktree-prune-every-6h"
NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"


class Recorder:
    def __init__(self, error: str = "") -> None:
        self.rows: list[str] = []
        self.error = error

    def __call__(self, row: str) -> str:
        if self.error:
            return self.error
        self.rows.append(row)
        return ""


def _listing(statuses: list[str]) -> str:
    """``temporal workflow list --output json`` for closed runs given newest first."""
    return json.dumps(
        [
            {
                "execution": {"workflowId": f"run-{n}", "runId": f"id-{n}"},
                "closeTime": (NOW - timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "status": f"WORKFLOW_EXECUTION_STATUS_{status}",
            }
            for n, status in enumerate(statuses)
        ]
    )


def _runner(
    runs: dict[str, list[str]], *, broken: str = "", server: bool = True
) -> Callable[[list[str], float], tuple[int, str, str]]:
    def run(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
        if "health" in argv:
            return (0, "SERVING", "") if server else (1, "", "connection refused")
        if "task-queue" in argv:
            polled = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
            return 0, json.dumps({"pollers": [{"lastAccessTime": polled}]}), ""
        query = argv[argv.index("--query") + 1]
        schedule = query.split("'")[1]
        if schedule == broken:
            return 1, "", "visibility unavailable"
        return 0, _listing(runs.get(schedule, [])), ""

    return run


def _tick(
    append: Recorder,
    state: Path,
    runs: dict[str, list[str]],
    *,
    broken: str = "",
    server: bool = True,
    minute: int = 0,
) -> ModelTemporalHealthAlarmResult:
    facts = read_facts(
        SETTINGS,
        now=NOW + timedelta(minutes=minute),
        runner=_runner(runs, broken=broken, server=server),
    )
    handler = HandlerTemporalHealthAlarm(settings=SETTINGS, append=append)
    return handler.handle(
        ModelTemporalHealthAlarmRequest(facts=facts, host="alarm-host", state_dir=state)
    )


def test_two_timed_out_runs_raise_one_row_then_one_recovery(tmp_path: Path) -> None:
    rec = Recorder()
    failing = {CLOSER: ["TIMED_OUT", "TIMED_OUT", "COMPLETED"]}
    for minute in range(3):
        result = _tick(rec, tmp_path, failing, minute=minute)
    assert result.verdict == "unhealthy"
    assert result.reasons == ("run-not-completed",)
    assert len(rec.rows) == 1, rec.rows
    for cell in (
        "src=alarm",
        "alarm=temporal-down",
        "state=alarm",
        f"schedule={CLOSER}",
        "reasons=run-not-completed",
        "host=alarm-host",
    ):
        assert f"| {cell} |" in rec.rows[0]

    completed = {CLOSER: ["COMPLETED", "TIMED_OUT", "TIMED_OUT"]}
    for minute in range(3, 6):
        result = _tick(rec, tmp_path, completed, minute=minute)
    assert result.verdict == "healthy"
    assert len(rec.rows) == 2, rec.rows
    assert "| state=recovered |" in rec.rows[1]
    assert f"| schedule={CLOSER} |" in rec.rows[1]
    assert "episode=2026-11-16T16:00:00Z" in rec.rows[1]


def test_fewer_than_two_failed_newest_runs_is_quiet(tmp_path: Path) -> None:
    rec = Recorder()
    for runs in (
        ["TIMED_OUT"],
        ["TIMED_OUT", "COMPLETED", "FAILED"],
        ["COMPLETED", "FAILED"],
        [],
    ):
        assert _tick(rec, tmp_path, {CLOSER: runs}).verdict == "healthy"
    assert rec.rows == []


def test_each_schedule_has_its_own_episode(tmp_path: Path) -> None:
    rec = Recorder()
    _tick(rec, tmp_path, {CLOSER: ["FAILED", "TERMINATED"]})
    _tick(
        rec,
        tmp_path,
        {CLOSER: ["FAILED", "TERMINATED"], PRUNE: ["CANCELED", "TIMED_OUT"]},
        minute=1,
    )
    assert len(rec.rows) == 2, rec.rows
    assert f"| schedule={CLOSER} |" in rec.rows[0]
    assert f"| schedule={PRUNE} |" in rec.rows[1]


def test_an_unread_schedule_is_named_and_does_not_recover(tmp_path: Path) -> None:
    rec = Recorder()
    failing = {CLOSER: ["TIMED_OUT", "TIMED_OUT"]}
    _tick(rec, tmp_path, failing)
    result = _tick(rec, tmp_path, failing, broken=CLOSER, minute=1)
    assert result.unread_schedules == (CLOSER,)
    assert result.reasons == ("run-not-completed",)
    down = _tick(rec, tmp_path, failing, server=False, minute=2)
    assert "server-down" in down.reasons
    assert not any("state=recovered" in row for row in rec.rows), rec.rows


def test_unappended_row_is_retried(tmp_path: Path) -> None:
    failing = {CLOSER: ["TIMED_OUT", "TIMED_OUT"]}
    _tick(Recorder(error="bus down"), tmp_path, failing)
    rec = Recorder()
    _tick(rec, tmp_path, failing, minute=1)
    assert len(rec.rows) == 1


def _schedule_ids(node: object) -> set[str]:
    if isinstance(node, dict):
        found = (
            {node["schedule_id"]} if isinstance(node.get("schedule_id"), str) else set()
        )
        return found.union(*(_schedule_ids(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_schedule_ids(v) for v in node))
    return set()


def test_every_schedule_a_node_contract_declares_is_read() -> None:
    declared: set[str] = set()
    for contract in NODES.glob("*/contract.yaml"):
        declared |= _schedule_ids(yaml.safe_load(contract.read_text(encoding="utf-8")))
    assert CLOSER in declared
    own = yaml.safe_load(
        (NODES / "node_temporal_health_alarm_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert declared - set(own["config"].get("schedules", [])) == set()
