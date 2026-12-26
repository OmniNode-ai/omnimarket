# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the facts through the Temporal CLI: cluster health, the pollers of the worker's task queue, and the newest
closed runs of each declared schedule.

A CLI that is missing, times out or exits non-zero reads as the server not answering; a task queue with no listed
poller reads as the worker not polling. The newest poll is the latest ``lastAccessTime`` among the listed pollers.
A schedule whose run list cannot be read is named as unread; after one timed-out list the rest are not tried.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelScheduleRuns,
    ModelTemporalHealthFacts,
    ModelTemporalHealthSettings,
)

# A runner takes an argv and returns (exit code, stdout, stderr).
Runner = Callable[[list[str], float], tuple[int, str, str]]


def run_cli(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except FileNotFoundError as missing:
        return 127, "", f"not found: {missing.filename}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout_s:g}s"
    return done.returncode, done.stdout, done.stderr


def _access_times(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("lastAccessTime", "last_access_time") and isinstance(value, str):
                yield value
            else:
                yield from _access_times(value)
    elif isinstance(node, list):
        for item in node:
            yield from _access_times(item)


def _parse_time(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _tail(text: str) -> str:
    return " ".join(text.split())[-160:]


# A timeout (124) or a remote shell that could not connect (255) says nothing about the environment.
_ENVIRONMENT_UNREAD_EXITS = (124, 255)
_STATUS_PREFIX = "WORKFLOW_EXECUTION_STATUS_"
# Closed runs only; a run that continued as new has not ended, its successor has.
_CLOSED_RUNS_QUERY = (
    "TemporalScheduledById = '{schedule_id}' AND ExecutionStatus != 'Running'"
    " AND ExecutionStatus != 'ContinuedAsNew'"
)
_RUNS_READ = 2


def _closed_statuses(out: str) -> tuple[str, ...] | None:
    """The statuses of a ``workflow list`` document, newest close first; None when it is not such a document."""
    try:
        document: object = json.loads(out)
    except ValueError:
        return None
    if not isinstance(document, list):
        return None
    runs: list[tuple[datetime, str]] = []
    for item in document:
        if not isinstance(item, dict):
            return None
        closed = _parse_time(str(item.get("closeTime", "")))
        status = str(item.get("status", "")).removeprefix(_STATUS_PREFIX)
        if closed is None or not status:
            return None
        runs.append((closed, status.replace("_", "").lower()))
    runs.sort(key=lambda run: run[0], reverse=True)
    return tuple(status for _, status in runs)


def _read_schedule_runs(
    settings: ModelTemporalHealthSettings, runner: Runner
) -> tuple[tuple[ModelScheduleRuns, ...], tuple[str, ...]]:
    read: list[ModelScheduleRuns] = []
    unread: list[str] = []
    timed_out = False
    for schedule_id in settings.schedules:
        statuses = None
        if not timed_out:
            code, out, _ = runner(
                [
                    settings.temporal_cli,
                    "workflow",
                    "list",
                    "--address",
                    settings.address,
                    "--namespace",
                    settings.namespace,
                    "--query",
                    _CLOSED_RUNS_QUERY.format(schedule_id=schedule_id),
                    "--limit",
                    str(_RUNS_READ),
                    "--output",
                    "json",
                ],
                settings.cli_timeout_s,
            )
            timed_out = code == 124
            if code == 0:
                statuses = _closed_statuses(out)
        if statuses is None:
            unread.append(schedule_id)
        else:
            read.append(ModelScheduleRuns(schedule_id=schedule_id, statuses=statuses))
    return tuple(read), tuple(unread)


def _read_environment(
    settings: ModelTemporalHealthSettings, runner: Runner
) -> tuple[bool | None, str]:
    """Whether the watched shared environment imports, and the detail of a failed or unread import.

    Only the error's type name is kept from the output: its message may quote values.
    """
    if not settings.environment_import_command:
        return None, ""
    code, _, err = runner(
        list(settings.environment_import_command), settings.cli_timeout_s
    )
    if code == 0:
        return True, ""
    if code in _ENVIRONMENT_UNREAD_EXITS:
        return None, f"environment import not read exit={code}"
    lines = err.strip().splitlines()
    error = lines[-1].split(":", 1)[0] if lines else ""
    return False, f"environment import exit={code} {_tail(error)}".strip()


def read_facts(
    settings: ModelTemporalHealthSettings,
    *,
    now: datetime | None = None,
    runner: Runner = run_cli,
) -> ModelTemporalHealthFacts:
    read_at = now or datetime.now(UTC)
    common = ["--address", settings.address, "--namespace", settings.namespace]
    imports, import_detail = _read_environment(settings, runner)
    code, out, err = runner(
        [
            settings.temporal_cli,
            "operator",
            "cluster",
            "health",
            "--address",
            settings.address,
        ],
        settings.cli_timeout_s,
    )
    if code != 0 or "SERVING" not in out.upper():
        return ModelTemporalHealthFacts(
            read_at=read_at,
            server_answers=False,
            worker_polling=False,
            detail=f"cluster health exit={code} {_tail(err or out)} {import_detail}".strip(),
            unread_schedules=settings.schedules,
            environment_imports=imports,
        )
    schedule_runs, unread = _read_schedule_runs(settings, runner)
    code, out, err = runner(
        [
            settings.temporal_cli,
            "task-queue",
            "describe",
            "--task-queue",
            settings.task_queue,
            *common,
            "--output",
            "json",
        ],
        settings.cli_timeout_s,
    )
    if code != 0:
        return ModelTemporalHealthFacts(
            read_at=read_at,
            server_answers=True,
            worker_polling=False,
            detail=f"task-queue describe exit={code} {_tail(err or out)} {import_detail}".strip(),
            environment_imports=imports,
            schedule_runs=schedule_runs,
            unread_schedules=unread,
        )
    try:
        document: object = json.loads(out or "null")
    except ValueError:
        document = None
    times = [t for t in (_parse_time(s) for s in _access_times(document)) if t]
    newest = max(times) if times else None
    return ModelTemporalHealthFacts(
        read_at=read_at,
        server_answers=True,
        worker_polling=bool(times),
        newest_poll_at=newest,
        detail=f"pollers={len(times)} task_queue={settings.task_queue} {import_detail}".strip(),
        environment_imports=imports,
        schedule_runs=schedule_runs,
        unread_schedules=unread,
    )
