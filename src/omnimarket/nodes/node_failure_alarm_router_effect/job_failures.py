# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Job failures read from Temporal runs and the worker unit's journal (OMN-26483).

A scheduled workflow failed every run for days and its worker unit restarted 1,211 times; the only alarm line went to
the tick's own stderr and the health check read server up, poller present and poll age. Two readers close that:

``job-failure``        a scheduled workflow whose newest ``min_failed_runs`` runs all failed
``unit-restart-loop``  a worker unit that restarted ``min_unit_restarts`` times inside ``restart_window_minutes``

Each cause names the job, the count and the newest error line, and is a BLOCKER to the orchestrator lane. The readers
take JSON lines: the Temporal CLI's ``workflow list --output jsonl`` records or ``journalctl --output json`` records,
or the plain ``job``/``status``/``close_time``/``error`` and ``unit``/``at``/``message`` shapes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_failure_alarm_router_effect.causes import (
    Cause,
    OpenCause,
    cell,
    parse_stamp,
    stamp_of,
)
from omnimarket.nodes.node_failure_alarm_router_effect.rules import (
    ModelJobFailureRules,
)

JOB_FAILURE = "job-failure"
UNIT_RESTART_LOOP = "unit-restart-loop"
WORKFLOW_OVERDUE = "workflow-overdue"
JOB_CLASSES = frozenset({JOB_FAILURE, UNIT_RESTART_LOOP, WORKFLOW_OVERDUE})

_FAILED_STATUSES = frozenset({"failed", "timedout", "timed_out", "terminated"})
_RESTART = re.compile(r"scheduled restart job|restart counter is at", re.IGNORECASE)
_COUNTER = re.compile(r"restart counter is at (?P<count>\d+)", re.IGNORECASE)
_ERROR_LINE = re.compile(
    r"traceback|error|exception|refused|failed|exit-code|status=\d", re.IGNORECASE
)
_SCHEDULED_ID = re.compile(
    r"^temporal-scheduled-(?P<job>.+?)(?:-\d{4}-\d{2}-\d{2}T.*)?$"
)


# The Temporal CLI list of recent runs, used when an installed overlay names no ``job_runs_command``. The CLI reads its
# own server address and namespace from the environment it runs in, so the command names neither.
DEFAULT_JOB_RUNS_COMMAND = "temporal workflow list --output jsonl --limit 50"


@dataclass(frozen=True)
class JobRun:
    job: str
    at: datetime
    failed: bool
    error: str


@dataclass(frozen=True)
class UnitEvent:
    unit: str
    at: datetime
    restart: bool
    message: str
    is_error: bool


def _records(lines: list[str]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _moment(value: object) -> datetime | None:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        return datetime.fromtimestamp(
            number / 1_000_000 if number > 1e14 else number, UTC
        )
    text = _text(value)
    if not text:
        return None
    try:
        return parse_stamp(text)
    except ValueError:
        return None


def parse_job_runs(lines: list[str]) -> list[JobRun]:
    """Closed runs of scheduled workflows, oldest first; a run still open or a line that is no run is skipped."""
    runs: list[JobRun] = []
    for record in _records(lines):
        execution = record.get("execution")
        execution = execution if isinstance(execution, dict) else {}
        kind = record.get("type")
        kind = kind if isinstance(kind, dict) else {}
        job = _text(record.get("job")) or _text(kind.get("name"))
        workflow_id = _text(execution.get("workflowId")) or _text(
            record.get("workflow_id")
        )
        scheduled = _SCHEDULED_ID.match(workflow_id)
        if scheduled:
            job = scheduled["job"]
        job = job or workflow_id
        status = (
            _text(record.get("status"))
            .lower()
            .removeprefix("workflow_execution_status_")
        )
        at = _moment(record.get("close_time") or record.get("closeTime"))
        if not job or not status or at is None or status == "running":
            continue
        error = (
            _text(record.get("error"))
            or _text(record.get("failure"))
            or _text(record.get("statusMessage"))
        )
        runs.append(
            JobRun(
                job=job,
                at=at,
                failed=status in _FAILED_STATUSES,
                error=cell(error.splitlines()[0] if error else "no error line read"),
            )
        )
    runs.sort(key=lambda run: run.at)
    return runs


def parse_unit_events(lines: list[str], host: str = "") -> list[UnitEvent]:
    """Journal records of units, oldest first: restarts and error-like messages; ``host`` prefixes the unit name."""
    events: list[UnitEvent] = []
    for record in _records(lines):
        unit = (
            _text(record.get("unit"))
            or _text(record.get("UNIT"))
            or _text(record.get("_SYSTEMD_UNIT"))
        )
        message = _text(record.get("message")) or _text(record.get("MESSAGE"))
        at = _moment(record.get("at") or record.get("__REALTIME_TIMESTAMP"))
        if not unit or not message or at is None:
            continue
        priority = record.get("priority", record.get("PRIORITY"))
        try:
            urgent = int(str(priority)) <= 3
        except ValueError:
            urgent = False
        restart = bool(_RESTART.search(message))
        events.append(
            UnitEvent(
                unit=f"{host}/{unit}" if host else unit,
                at=at,
                restart=restart,
                message=cell(message.splitlines()[-1]),
                is_error=not restart and (urgent or bool(_ERROR_LINE.search(message))),
            )
        )
    events.sort(key=lambda event: event.at)
    return events


def parse_workflow_runs(lines: list[str]) -> list[JobRun]:
    """The listed runs of workflows, oldest first, stamped with the time each was created."""
    records: list[dict[str, object]] = []
    for record in _records(lines):
        result = record.get("result")
        listed = result.get("runs") if isinstance(result, dict) else None
        if isinstance(listed, list):
            records.extend(run for run in listed if isinstance(run, dict))
        else:
            records.append(record)
    runs: list[JobRun] = []
    for record in records:
        job = _text(record.get("name"))
        at = _moment(record.get("created_at"))
        if job and at is not None:
            runs.append(JobRun(job=job, at=at, failed=False, error=""))
    runs.sort(key=lambda run: run.at)
    return runs


def workflow_overdue_causes(
    runs: list[JobRun], now: datetime, max_age: timedelta
) -> list[Cause]:
    """A workflow whose newest run is older than ``max_age``.

    The cause starts at the moment it became overdue, so a later silence after a recovery opens a new one.
    """
    newest = {run.job: run.at for run in runs}
    return [
        Cause(
            WORKFLOW_OVERDUE,
            job,
            stamp_of(at + max_age),
            cell(f"no run since {stamp_of(at)}"),
            blocker=True,
        )
        for job, at in newest.items()
        if now - at > max_age
    ]


def job_failure_causes(runs: list[JobRun], rules: ModelJobFailureRules) -> list[Cause]:
    """A job whose newest ``min_failed_runs`` runs all failed; it names the count and the newest error line."""
    found: list[Cause] = []
    for job in dict.fromkeys(run.job for run in runs):
        streak: list[JobRun] = []
        for run in reversed([r for r in runs if r.job == job]):
            if not run.failed:
                break
            streak.append(run)
        if len(streak) < rules.min_failed_runs:
            continue
        streak.reverse()
        found.append(
            Cause(
                JOB_FAILURE,
                job,
                stamp_of(streak[0].at),
                cell(f"{len(streak)} failed runs in a row, error: {streak[-1].error}"),
                blocker=True,
            )
        )
    return found


def unit_restart_causes(
    events: list[UnitEvent], now: datetime, rules: ModelJobFailureRules
) -> list[Cause]:
    """A unit with ``min_unit_restarts`` restarts inside the window ending now."""
    since = now - timedelta(minutes=rules.restart_window_minutes)
    found: list[Cause] = []
    for unit in dict.fromkeys(event.unit for event in events):
        mine = [event for event in events if event.unit == unit]
        restarts = [event for event in mine if event.restart and event.at >= since]
        if len(restarts) < rules.min_unit_restarts:
            continue
        errors = [
            event for event in mine if event.is_error and event.at <= restarts[-1].at
        ]
        error = errors[-1].message if errors else "no error line in the journal"
        counter = _COUNTER.search(restarts[-1].message)
        total = f", NRestarts {counter['count']}" if counter else ""
        found.append(
            Cause(
                UNIT_RESTART_LOOP,
                unit,
                stamp_of(restarts[0].at),
                cell(
                    f"{len(restarts)} restarts in {rules.restart_window_minutes} minutes{total}, error: {error}"
                ),
                blocker=True,
            )
        )
    return found


def job_resolution(
    opened: OpenCause,
    runs: list[JobRun],
    events: list[UnitEvent],
    now: datetime,
    rules: ModelJobFailureRules,
) -> datetime | None:
    """When an open job-failure or unit-restart-loop cause ended, or None while it has not."""
    first = parse_stamp(opened.first_at)
    if opened.failure_class == WORKFLOW_OVERDUE:
        for run in runs:
            if run.job == opened.subject and run.at > first:
                return run.at
        return None
    if opened.failure_class == JOB_FAILURE:
        for run in runs:
            if run.job == opened.subject and run.at > first and not run.failed:
                return run.at
        return None
    if opened.failure_class == UNIT_RESTART_LOOP:
        window = timedelta(minutes=rules.restart_window_minutes)
        restarts = [e for e in events if e.unit == opened.subject and e.restart]
        if restarts and now - restarts[-1].at >= window:
            return restarts[-1].at + window
    return None


__all__ = [
    "DEFAULT_JOB_RUNS_COMMAND",
    "JOB_CLASSES",
    "JOB_FAILURE",
    "UNIT_RESTART_LOOP",
    "WORKFLOW_OVERDUE",
    "JobRun",
    "UnitEvent",
    "job_failure_causes",
    "job_resolution",
    "parse_job_runs",
    "parse_unit_events",
    "parse_workflow_runs",
    "unit_restart_causes",
    "workflow_overdue_causes",
]
