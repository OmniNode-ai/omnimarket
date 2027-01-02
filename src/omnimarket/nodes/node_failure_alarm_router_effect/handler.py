# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One alarm per cause, to the live orchestrator's inbox and the operator's push channel (OMN-26483).

Failure rows were written and nothing read them. On 2026-11-22 the landing controller refused every tick for
about an hour with its refusal kind only in its own ticks.jsonl, and the throughput tick sent 112 identical MSGs
to a lane name that did not exist (0 ACKs). This node reads four failure classes and delivers each cause once:

``controller-refusal``  the controller refused three ticks in a row (ticks.jsonl); names the kind and first tick
``held-roll-command``   a held roll command older than 30 minutes: a typed gap, the gate state is not in rows
``ledger-refused``      a TERMINAL or STATUS row of a lane that ended ledger-refused (exit 70)
``main-red``            the STATUS rows the red-main alarm node already writes; its detection is not rebuilt

The cause key is class plus subject. One alarm row and one delivery exist per key until a resolved row is
written, and a resolved row carries the minutes the cause lasted. The orchestrator lane is resolved from the live
open CLAIM rows when the alarm is delivered, never from a name written into this code; an addressee that resolves to
no live lane is itself an alarm to the push channel. The push channel is the ``alert_command`` field the host
reconcile alarm uses. The row is written through the runtime's declared bus append command before the post, and
the post says sent only when the writer took the row. A source that parses to zero rows refuses loudly (the
2026-11-22 refusal was exactly "positive control failed: zero CLAIM rows parsed"), and each fire first feeds a
synthetic failure through in-memory sinks and refuses if one alarm does not reach both destinations.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.ledger_append_via_node import (
    HOST_BUS_APPEND_COMMAND_ENV,
    append_row_via_bus,
)
from omnimarket.handlers.ledger_row_grammar import Row, parse_row
from omnimarket.handlers.node_overlay_reader import (
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.model_runtime_tick_schedule import (
    ModelRuntimeTickScheduleConfig,
    scheduled_fire,
)
from omnimarket.nodes.node_failure_alarm_router_effect.causes import (
    ALARM_CELL,
    HELD_ROLL,
    HELD_ROLL_GAP,
    RESOLVED_CELL,
    ROUTER_LANE,
    Cause,
    Tick,
    cell,
    controller_cause,
    lasted_minutes,
    live_orchestrator,
    open_and_resolved,
    parse_ticks,
    resolution,
    row_causes,
    stamp_of,
)
from omnimarket.nodes.node_failure_alarm_router_effect.detectors import (
    extra_causes,
)
from omnimarket.nodes.node_failure_alarm_router_effect.detectors import (
    resolution as extra_resolution,
)
from omnimarket.nodes.node_failure_alarm_router_effect.host_units import (
    declared_host_units,
)
from omnimarket.nodes.node_failure_alarm_router_effect.job_failures import (
    DEFAULT_JOB_RUNS_COMMAND,
    JOB_CLASSES,
    WORKFLOW_OVERDUE,
    JobRun,
    UnitEvent,
    job_failure_causes,
    job_resolution,
    parse_job_runs,
    parse_unit_events,
    parse_workflow_runs,
    unit_restart_causes,
    workflow_overdue_causes,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelAlarmGap,
    ModelCauseAlarm,
    ModelCauseResolved,
    ModelFailureAlarmRequest,
    ModelFailureAlarmResult,
)
from omnimarket.nodes.node_failure_alarm_router_effect.rules import (
    ModelFailureAlarmRules,
    ModelJobFailureRules,
    load_rules,
)

TICKET = "OMN-26483"
JOB_GAP = "job-failure"
UNIT_GAP = "unit-restart-loop"
NODE_NAME = "node_failure_alarm_router_effect"
ACTOR = "node:node_failure_alarm_router_effect"
COMMAND_TIMEOUT_S = 60
_SELF_CHECK_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_SELF_CHECK_ORCHESTRATOR = "orchestrator-selfcheck"
_SELF_CHECK_LANE = "selfcheck-synthetic"


class PositiveControlFailedError(RuntimeError):
    """A source that should hold rows parsed to none; the fire refuses rather than read a clean bill."""


class SelfCheckFailedError(RuntimeError):
    """A synthetic failure row did not reach both destinations."""


class InterpreterMissingError(RuntimeError):
    """A command's executable (the interpreter) is not on this host; the fire refuses naming it."""


PYTHON_TOKEN = "{python}"


def _check_executable(path: str) -> None:
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise InterpreterMissingError(
            f"interpreter not found or not executable: {path}"
        )


def _absent_host_venv_python(executable: str) -> bool:
    """A host checkout's ``.venv/bin/python`` an overlay names that this runtime does not have.

    The interpreter comes from the running environment, never from a host path baked into an overlay.
    """
    path = Path(executable)
    return (
        path.is_absolute()
        and path.parent.name == "bin"
        and path.parent.parent.name == ".venv"
        and path.name.startswith("python")
        and not (path.is_file() and os.access(path, os.X_OK))
    )


@dataclass(frozen=True)
class HostJournal:
    """The journal lines of one host's declared units, or why they could not be read."""

    host: str
    lines: list[str]
    error: str = ""


class FailureAlarmPorts(Protocol):
    def read_rows(self) -> list[str]: ...
    def read_ticks(self) -> list[str] | None:
        """The controller's tick lines, or None when no ticks source is configured."""

    def read_job_runs(self) -> list[str] | None:
        """The scheduled workflow runs, one JSON object per line, or None when no source is configured."""

    def read_unit_restarts(self) -> list[str] | None:
        """The worker unit's journal, one JSON object per line, or None when no source is configured."""

    def read_workflow_runs(self) -> list[str] | None:
        """The listing of the watched workflow's runs, or None when no source is configured."""

    def read_host_units(self, rules: ModelJobFailureRules) -> list[HostJournal] | None:
        """One journal read per host of the declared units, or None when no units document is configured."""

    def append(self, request_id: str, rows: list[str]) -> None: ...
    def push(self, text: str) -> None: ...


class CommandPorts:
    """Files and commands the request names: rows from a file or a command, the push channel by command."""

    def __init__(self, request: ModelFailureAlarmRequest) -> None:
        if not request.alert_command.strip():
            raise ValueError(
                "no operator push channel: alert_command is empty, so an alarm could not be delivered"
            )
        self._request = request
        self.interpreter = request.python_interpreter.strip() or sys.executable
        if any(
            PYTHON_TOKEN in command
            for command in (
                request.ledger_rows_command,
                request.alert_command,
            )
        ):
            _check_executable(self.interpreter)

    def _argv(self, command: str) -> list[str]:
        argv = shlex.split(command)
        if argv and (argv[0] == PYTHON_TOKEN or _absent_host_venv_python(argv[0])):
            argv[0] = self.interpreter
        return argv

    def _run(
        self, argv: list[str], *, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                argv,
                input=input_text,
                capture_output=True,
                text=True,
                timeout=COMMAND_TIMEOUT_S,
                check=False,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise InterpreterMissingError(
                f"command executable not found or not executable: {argv[0] if argv else ''}"
                f" ({type(exc).__name__})"
            ) from exc

    def read_rows(self) -> list[str]:
        request = self._request
        if request.ledger_rows_file:
            return (
                Path(request.ledger_rows_file).read_text(encoding="utf-8").splitlines()
            )
        if request.ledger_rows_command.strip():
            done = self._run(self._argv(request.ledger_rows_command))
            if done.returncode:
                raise RuntimeError(
                    f"ledger rows command exited {done.returncode}: {cell(done.stderr, 160)}"
                )
            return done.stdout.splitlines()
        raise ValueError(
            "no ledger rows source: name ledger_rows_file or ledger_rows_command"
        )

    def read_ticks(self) -> list[str] | None:
        request = self._request
        if not request.controller_ticks_path:
            return None
        lines = (
            Path(request.controller_ticks_path).read_text(encoding="utf-8").splitlines()
        )
        return lines[-request.controller_tick_tail :]

    def _read_command(self, command: str, what: str) -> list[str] | None:
        if not command.strip():
            return None
        done = self._run(self._argv(command))
        if done.returncode:
            raise RuntimeError(
                f"{what} command exited {done.returncode}: {cell(done.stderr, 160)}"
            )
        return done.stdout.splitlines()

    def read_job_runs(self) -> list[str] | None:
        command = self._request.job_runs_command.strip() or DEFAULT_JOB_RUNS_COMMAND
        return self._read_command(command, "job runs")

    def read_unit_restarts(self) -> list[str] | None:
        return self._read_command(self._request.unit_journal_command, "unit journal")

    def read_workflow_runs(self) -> list[str] | None:
        return self._read_command(self._request.workflow_runs_command, "workflow runs")

    def read_host_units(self, rules: ModelJobFailureRules) -> list[HostJournal] | None:
        request = self._request
        if not request.host_units_files:
            return None
        command = (
            request.host_unit_journal_command.strip() or rules.host_unit_journal_command
        )
        # Twice the alarm window: a loop that stopped must still be seen, so its open cause can be resolved.
        since = f"--since=-{2 * rules.restart_window_minutes}min"
        found: list[HostJournal] = []
        for host, units in declared_host_units(request.host_units_files).items():
            argv = [part.replace("{host}", host) for part in self._argv(command)]
            argv += [since, *(part for unit in units for part in ("-u", unit))]
            try:
                done = self._run(argv)
            except (subprocess.TimeoutExpired, InterpreterMissingError) as exc:
                found.append(HostJournal(host, [], cell(exc, 160)))
                continue
            # journalctl exits 0 and reads nothing for a user that may not read the system journal.
            if done.returncode or "not seeing messages from other users" in done.stderr:
                found.append(
                    HostJournal(
                        host, [], f"exit {done.returncode}: {cell(done.stderr, 160)}"
                    )
                )
                continue
            found.append(HostJournal(host, done.stdout.splitlines()))
        return found

    def append(self, request_id: str, rows: list[str]) -> None:
        ok, detail = append_row_via_bus(
            "\n".join(rows),
            lane=ROUTER_LANE,
            request_id=uuid.UUID(request_id),
            command_env=HOST_BUS_APPEND_COMMAND_ENV,
            timeout_s=COMMAND_TIMEOUT_S,
        )
        if not ok:
            raise RuntimeError(f"ledger writer refused: {detail}")

    def push(self, text: str) -> None:
        done = self._run([*self._argv(self._request.alert_command), text])
        if done.returncode:
            raise RuntimeError(
                f"push command exited {done.returncode}: {cell(done.stderr or done.stdout, 160)}"
            )


class _MemoryPorts:
    """The self-check's sinks: nothing leaves the process."""

    def __init__(self, rows: list[str]) -> None:
        self.rows = rows
        self.appended: list[str] = []
        self.pushed: list[str] = []

    def read_rows(self) -> list[str]:
        return list(self.rows)

    def read_ticks(self) -> list[str] | None:
        return []

    def read_job_runs(self) -> list[str] | None:
        return None

    def read_unit_restarts(self) -> list[str] | None:
        return None

    def read_workflow_runs(self) -> list[str] | None:
        return None

    def read_host_units(self, rules: ModelJobFailureRules) -> list[HostJournal] | None:
        return None

    def append(self, request_id: str, rows: list[str]) -> None:
        self.appended.extend(rows)
        self.rows.extend(rows)

    def push(self, text: str) -> None:
        self.pushed.append(text)


def _deliver_message(
    ports: FailureAlarmPorts, request_id: str, rows: list[str], push_text: str
) -> str:
    """Write the rows first, then post: a writer that refused the row leaves nothing claimed as sent.

    The push's own text comes back when the push did not go, so the caller keeps it for the next fire;
    the row is already written and is never sent twice.
    """
    ports.append(request_id, rows)
    try:
        ports.push(push_text)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return push_text
    return ""


def _alarm_rows(
    cause: Cause, orchestrator: str | None, now: datetime, request_id: str
) -> list[str]:
    at = stamp_of(now)
    status = (
        f"{at} | STATUS | lane={ROUTER_LANE} | actor={ACTOR} | model=none | src=alarm"
        f" | alarm={ALARM_CELL} | cause={cause.key} | class={cause.failure_class}"
        f" | subject={cell(cause.subject, 120)} | kind={cell(cause.kind)} | first_at={cause.first_at}"
        f" | to={orchestrator or 'none'}{f' | owner={cause.owner}' if cause.owner else ''} | req={request_id}"
        f" | {cause.failure_class} {cell(cause.subject, 120)}: {cell(cause.kind)}, first seen {cause.first_at}"
    )
    rows = [status]
    if orchestrator is not None:
        rows.append(
            f"{at} | MSG | from={ROUTER_LANE} | to={orchestrator} | id={at}-{ROUTER_LANE}-{request_id[:8]}"
            f" | req={request_id} | {orchestrator}: {'BLOCKER ' if cause.blocker else ''}{cause.failure_class} on"
            f" {cell(cause.subject, 120)}: {cell(cause.kind)}; first {cause.first_at}"
        )
    return rows


def _alarm_text(cause: Cause) -> str:
    """The alarm's own words (class, subject, kind, first seen, owner) with no destination claimed."""
    text = f"ALARM {cause.failure_class} {cell(cause.subject, 120)}: {cell(cause.kind)}; first {cause.first_at}"
    if cause.owner:
        text += f"; owner {cause.owner}"
    return text


def _push_text(cause: Cause, orchestrator: str | None) -> str:
    text = _alarm_text(cause)
    if orchestrator is None:
        return f"{text}; no live orchestrator lane, so no inbox message was written"
    return f"{text}; inbox message sent to {orchestrator}"


def _resolved_row(
    key: str,
    failure_class: str,
    subject: str,
    first_at: str,
    resolved: datetime,
    now: datetime,
) -> str:
    minutes = lasted_minutes(first_at, resolved)
    return (
        f"{stamp_of(now)} | STATUS | lane={ROUTER_LANE} | actor={ACTOR} | model=none | src=alarm"
        f" | alarm={RESOLVED_CELL} | cause={key} | class={failure_class} | subject={cell(subject, 120)}"
        f" | first_at={first_at} | resolved_at={stamp_of(resolved)} | lasted_minutes={minutes}"
        f" | {failure_class} {cell(subject, 120)} ended after {minutes} minutes"
    )


def _recovered_msg(
    orchestrator: str,
    failure_class: str,
    subject: str,
    minutes: int,
    now: datetime,
    request_id: str,
) -> str:
    at = stamp_of(now)
    return (
        f"{at} | MSG | from={ROUTER_LANE} | to={orchestrator} | id={at}-{ROUTER_LANE}-{request_id[:8]}"
        f" | req={request_id} | {orchestrator}: RECOVERED {failure_class} on {cell(subject, 120)}"
        f" after {minutes} minutes"
    )


def _read_host_units(
    ports: FailureAlarmPorts, rules: ModelJobFailureRules
) -> tuple[list[UnitEvent], list[ModelAlarmGap]]:
    """Restarts of every declared host unit; an unconfigured, unreadable or partly unread source is a named gap."""
    try:
        journals = ports.read_host_units(rules)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        reason = f"declared host units unreadable: {cell(exc, 160)}"
        return [], [ModelAlarmGap(failure_class=UNIT_GAP, reason=reason)]
    if journals is None:
        reason = "no declared host units document is configured, so a restarting host unit is not read"
        return [], [ModelAlarmGap(failure_class=UNIT_GAP, reason=reason)]
    events: list[UnitEvent] = []
    gaps: list[ModelAlarmGap] = []
    for journal in journals:
        if journal.error:
            reason = f"unit journal of host {journal.host} unreadable: {journal.error}"
            gaps.append(ModelAlarmGap(failure_class=UNIT_GAP, reason=reason))
        events.extend(parse_unit_events(journal.lines, journal.host))
    events.sort(key=lambda event: event.at)
    return events, gaps


def _read_job_sources(
    ports: FailureAlarmPorts,
) -> tuple[list[JobRun], list[UnitEvent], list[ModelAlarmGap]]:
    """The scheduled workflow runs and the worker unit journal; a source that is missing or fails is a named gap."""
    gaps: list[ModelAlarmGap] = []
    runs: list[JobRun] = []
    events: list[UnitEvent] = []
    for name, reader in (
        ("scheduled workflow runs", ports.read_job_runs),
        ("worker unit journal", ports.read_unit_restarts),
    ):
        try:
            lines = reader()
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            gaps.append(
                ModelAlarmGap(
                    failure_class=JOB_GAP, reason=f"{name} unreadable: {cell(exc, 160)}"
                )
            )
            continue
        if lines is None:
            gaps.append(
                ModelAlarmGap(
                    failure_class=JOB_GAP,
                    reason=f"no {name} source is configured, so a failing job there is not read",
                )
            )
        elif name.startswith("scheduled"):
            runs = parse_job_runs(lines)
        else:
            events = parse_unit_events(lines)
    return runs, events, gaps


def _read_overdue(
    ports: FailureAlarmPorts, max_age_hours: float | None
) -> tuple[list[JobRun], list[ModelAlarmGap]]:
    """The watched workflow's runs; a source or limit that is missing, or a listing of zero runs, is a named gap."""

    def gap(reason: str) -> tuple[list[JobRun], list[ModelAlarmGap]]:
        return [], [ModelAlarmGap(failure_class=WORKFLOW_OVERDUE, reason=reason)]

    try:
        lines = ports.read_workflow_runs()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return gap(f"workflow runs unreadable: {cell(exc, 160)}")
    if lines is None:
        return gap("no workflow_runs_command is configured, so no run age is judged")
    if max_age_hours is None:
        return gap("no workflow_max_age_hours is set, so no run age is judged")
    runs = parse_workflow_runs(lines)
    if not runs:
        return gap("the workflow listing parsed to zero runs, so no run age is judged")
    return runs, []


def _parse_rows(lines: list[str]) -> list[Row]:
    """Parse the ledger lines; zero rows from a non-empty source refuses loudly."""
    nonblank = [line for line in lines if line.strip()]
    if not nonblank:
        raise PositiveControlFailedError(
            "positive control failed: the ledger rows source is empty"
        )
    rows = [row for line in nonblank if (row := parse_row(line)) is not None]
    if not rows:
        raise PositiveControlFailedError(
            f"positive control failed: zero ledger rows parsed of {len(nonblank)} non-empty lines"
        )
    if any(" | CLAIM | " in line for line in nonblank) and not any(
        row.row_type == "CLAIM" for row in rows
    ):
        raise PositiveControlFailedError(
            "positive control failed: zero CLAIM rows parsed"
        )
    return rows


class HandlerFailureAlarmRouter:
    """Read the failure classes and deliver one alarm per cause to the orchestrator inbox and the push channel."""

    def __init__(
        self,
        *,
        ports: FailureAlarmPorts | None = None,
        rules: ModelFailureAlarmRules | None = None,
    ) -> None:
        self._ports = ports
        self._rules = rules or load_rules()
        self._posted_once: set[str] = set()
        self._unposted: dict[str, str] = {}

    def self_check(self) -> None:
        """Feed a synthetic failure row through in-memory sinks; raise unless one alarm reaches both."""
        lane = _SELF_CHECK_ORCHESTRATOR
        at = stamp_of(_SELF_CHECK_NOW)
        sinks = _MemoryPorts(
            [
                f"{at} | CLAIM | lane={lane} | actor=self-check | model=none | ticket={TICKET}"
                f" | est ~0 lane-hours; displaces nothing; ({TICKET}) | synthetic live orchestrator",
                f"{at} | TERMINAL | lane={_SELF_CHECK_LANE} | ticket={TICKET} | outcome=not-started"
                " | synthetic: status=ledger-refused exit 70",
            ]
        )
        request = ModelFailureAlarmRequest(now=_SELF_CHECK_NOW)
        result = self._evaluate(sinks, request, _SELF_CHECK_NOW)
        reached_inbox = any(
            f" | MSG | from={ROUTER_LANE} | to={lane} " in row for row in sinks.appended
        )
        if len(result.alarms) != 1 or not reached_inbox or len(sinks.pushed) != 1:
            raise SelfCheckFailedError(
                "self-check failed: a synthetic failure row did not reach both the orchestrator inbox"
                f" and the push channel (alarms={len(result.alarms)}, inbox={reached_inbox},"
                f" pushes={len(sinks.pushed)})"
            )

    def handle(self, request: ModelFailureAlarmRequest) -> ModelFailureAlarmResult:
        self.self_check()
        ports = self._ports or CommandPorts(request)
        now = request.now or datetime.now(UTC)
        # A row already written whose push did not go is retried here, never inside _evaluate (the self-check
        # runs that with in-memory sinks); a push that still refuses stays and is named in the result.
        retries: list[str] = []
        for key, text in list(self._unposted.items()):
            try:
                ports.push(text)
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.TimeoutExpired,
            ) as exc:
                retries.append(f"{key} push: {cell(exc, 160)}")
            else:
                del self._unposted[key]
        try:
            result = self._evaluate(ports, request, now)
        except PositiveControlFailedError as exc:
            self._push_once(
                ports, str(exc), f"ALARM failure alarm router refused to read: {exc}"
            )
            raise
        return result.model_copy(
            update={
                "self_check_passed": True,
                "failures": (*retries, *result.failures),
            }
        )

    def _push_once(self, ports: FailureAlarmPorts, key: str, text: str) -> None:
        if key in self._posted_once:
            return
        try:
            ports.push(text)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            # The key is remembered only when the push went out, so a down push channel is tried again.
            return
        self._posted_once.add(key)

    def _evaluate(
        self, ports: FailureAlarmPorts, request: ModelFailureAlarmRequest, now: datetime
    ) -> ModelFailureAlarmResult:
        rows = _parse_rows(ports.read_rows())
        tick_lines = ports.read_ticks()
        gaps = [ModelAlarmGap(failure_class=HELD_ROLL, reason=HELD_ROLL_GAP)]
        ticks: list[Tick] = []
        if tick_lines is None:
            gaps.append(
                ModelAlarmGap(
                    failure_class="controller-refusal",
                    reason="no controller ticks source is configured (controller_ticks_path is empty)",
                )
            )
        else:
            nonblank = [line for line in tick_lines if line.strip()]
            ticks = parse_ticks(nonblank)
            if nonblank and not ticks:
                raise PositiveControlFailedError(
                    f"positive control failed: zero controller tick lines parsed of {len(nonblank)}"
                )

        job_runs, unit_events, job_gaps = _read_job_sources(ports)
        gaps.extend(job_gaps)
        host_events, host_gaps = _read_host_units(ports, self._rules.job_failure)
        unit_events = [*unit_events, *host_events]
        gaps.extend(host_gaps)
        max_age_hours = request.workflow_max_age_hours
        workflow_runs, overdue_gaps = _read_overdue(ports, max_age_hours)
        gaps.extend(overdue_gaps)
        overdue = (
            workflow_overdue_causes(workflow_runs, now, timedelta(hours=max_age_hours))
            if max_age_hours is not None
            else []
        )
        open_causes, resolved_at = open_and_resolved(rows)
        since = now - timedelta(hours=request.lookback_hours)
        active = [
            *row_causes(rows, since),
            *extra_causes(rows, since, now, self._rules),
            *job_failure_causes(job_runs, self._rules.job_failure),
            *unit_restart_causes(unit_events, now, self._rules.job_failure),
            *overdue,
        ]
        controller = controller_cause(
            ticks, request.controller_subject, request.consecutive_refusals
        )
        if controller is not None:
            active.append(controller)

        failures: list[str] = []
        alarms: list[ModelCauseAlarm] = []
        found = live_orchestrator(rows, request.orchestrator_lane_pattern)
        orchestrator = found[0] if found else None
        orchestrator_source = found[1] if found else "none"
        for cause in active:
            if cause.key in open_causes:
                continue
            ended = resolved_at.get(cause.key)
            if (
                ended is not None
                and datetime.fromisoformat(cause.first_at.replace("Z", "+00:00"))
                <= ended
            ):
                continue
            request_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"onex:failure-alarm:{cause.key}:{cause.first_at}",
                )
            )
            try:
                unposted = _deliver_message(
                    ports,
                    request_id,
                    _alarm_rows(cause, orchestrator, now, request_id),
                    _push_text(cause, orchestrator),
                )
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.TimeoutExpired,
            ) as exc:
                reason = " ".join(str(exc).split())
                failures.append(f"{cause.key}: {reason}")
                # The writer did not take the row, so no inbox message is claimed; the operator is told once.
                self._push_once(
                    ports,
                    f"write:{cause.key}",
                    f"{_alarm_text(cause)}; the ledger writer did not take the row,"
                    f" so no inbox message is claimed: {reason}",
                )
                continue
            self._posted_once.discard(f"write:{cause.key}")
            if unposted:
                # The row is written; its push is kept for the next fire and this alarm names no operator post.
                self._unposted[cause.key] = unposted
                failures.append(
                    f"{cause.key} push: the row was written but the push did not go: {unposted}"
                )
                delivered_to: tuple[str, ...] = (
                    ("orchestrator-inbox",) if orchestrator else ()
                )
            else:
                delivered_to = (
                    ("orchestrator-inbox", "operator-push")
                    if orchestrator
                    else ("operator-push",)
                )
            alarms.append(
                ModelCauseAlarm(
                    cause=cause.key,
                    failure_class=cause.failure_class,
                    subject=cause.subject,
                    first_at=cause.first_at,
                    kind=cause.kind,
                    orchestrator=orchestrator,
                    orchestrator_source=orchestrator_source,
                    delivered_to=delivered_to,
                )
            )

        resolved: list[ModelCauseResolved] = []
        for key, opened in open_causes.items():
            ended_at = (
                resolution(opened, rows, ticks)
                or extra_resolution(opened, rows, self._rules)
                or job_resolution(
                    opened,
                    workflow_runs
                    if opened.failure_class == WORKFLOW_OVERDUE
                    else job_runs,
                    unit_events,
                    now,
                    self._rules.job_failure,
                )
            )
            if ended_at is None:
                continue
            row = _resolved_row(
                key,
                opened.failure_class,
                opened.subject,
                opened.first_at,
                ended_at,
                now,
            )
            request_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"onex:failure-alarm-resolved:{key}:{opened.first_at}",
                )
            )
            resolved_rows = [row]
            if opened.failure_class in JOB_CLASSES and orchestrator is not None:
                resolved_rows.append(
                    _recovered_msg(
                        orchestrator,
                        opened.failure_class,
                        opened.subject,
                        lasted_minutes(opened.first_at, ended_at),
                        now,
                        request_id,
                    )
                )
            try:
                ports.append(request_id, resolved_rows)
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.TimeoutExpired,
            ) as exc:
                reason = " ".join(str(exc).split())
                failures.append(f"{key} resolved row: {reason}")
                self._push_once(
                    ports,
                    f"resolved:{key}",
                    f"ALARM {opened.failure_class} {cell(opened.subject, 120)} ended, but the ledger"
                    f" writer did not take the resolved row, so no recovery is claimed: {reason}",
                )
                continue
            self._posted_once.discard(f"resolved:{key}")
            resolved.append(
                ModelCauseResolved(
                    cause=key,
                    resolved_at=stamp_of(ended_at),
                    lasted_minutes=lasted_minutes(opened.first_at, ended_at),
                )
            )
        return ModelFailureAlarmResult(
            alarms=tuple(alarms),
            resolved=tuple(resolved),
            gaps=tuple(gaps),
            failures=tuple(failures),
            rows_parsed=len(rows),
            ticks_parsed=len(ticks),
        )


class HandlerFailureAlarmRouterScheduled:
    """The runtime tick opens one fire per schedule window (``config.failure_alarm_router.schedule``); other ticks answer nothing.

    The sources and destinations of a fire are the deployment overlay's: the ledger rows command, the push command and the
    ledger writer command, none of them in a bus request.
    """

    def __init__(
        self,
        router: HandlerFailureAlarmRouter | None = None,
        request: ModelFailureAlarmRequest | None = None,
        config: ModelRuntimeTickScheduleConfig | None = None,
    ) -> None:
        self._router = router or HandlerFailureAlarmRouter()
        self._request = request
        self._config = config or load_rules().schedule
        self._refusals = ScheduledOverlayRefusalLatch(NODE_NAME)

    async def handle(self, request: ModelRuntimeTick) -> ModelFailureAlarmResult | None:
        fire = scheduled_fire(
            self._config,
            now=request.now,
            scheduled_at=request.scheduled_at,
            tick_interval_ms=request.tick_interval_ms,
            tick_id=request.tick_id,
            scheduler_id=request.scheduler_id,
        )
        if fire is None:
            return None
        try:
            settings = self._request or load_structured_overlay(
                NODE_NAME, ModelFailureAlarmRequest
            )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        try:
            result = await asyncio.to_thread(
                self._router.handle, settings.model_copy(update={"now": request.now})
            )
        except InterpreterMissingError as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        return result
