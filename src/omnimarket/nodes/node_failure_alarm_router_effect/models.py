# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the failure alarm router (OMN-26483)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelFailureAlarmRequest(BaseModel):
    """One fire of the router: where to read failure rows from and where to deliver an alarm.

    ``job_runs_command`` is an argv whose stdout is the recent runs of each scheduled workflow, one JSON object per
    line (the Temporal CLI's ``workflow list --output jsonl`` shape, or ``job``/``status``/``close_time``/``error``);
    ``workflow_runs_command`` is an argv whose stdout lists a workflow's runs (the ``onex scm run-list`` envelope,
    or one ``name``/``created_at`` object per line). ``workflow_max_age_hours`` is the age past which the newest run
    of a listed workflow is overdue; it is a limit, so it comes from the settings the overlay carries and has no
    default here. Either one empty is a named gap.
    ``unit_journal_command`` is an argv whose stdout is the worker unit's journal as JSON lines
    (``journalctl --output json``, or ``unit``/``at``/``message``). An empty command is a named gap, not a clean read.

    ``host_units_files`` are ``host_net_units.v1`` documents; the journal of every unit they declare is read, one
    command per host. ``host_unit_journal_command`` is that command, ``{host}`` standing for the host's name; empty
    means the contract's default. The window and the units are appended to it.

    ``ledger_rows_file`` (or ``ledger_rows_command``, an argv whose stdout is the rows) is the ledger the
    failure classes are read from. ``controller_ticks_path`` is the landing controller's ticks.jsonl. The
    operator push channel is ``alert_command``, the command field the host reconcile alarm already uses:
    the alarm text is appended to its argv as the last argument. Ledger rows are written through the
    runtime's declared bus append command (``append_row_via_bus``); ``ledger_append_command`` and ``host`` are
    still accepted so that an installed overlay loads, and neither is read. A command whose first token is ``{python}`` runs under ``python_interpreter``, the
    declared setting, which is the running environment's own interpreter when left empty.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime | None = None
    ledger_rows_file: str = ""
    ledger_rows_command: str = ""
    controller_ticks_path: str = ""
    job_runs_command: str = ""
    unit_journal_command: str = ""
    workflow_runs_command: str = ""
    workflow_max_age_hours: float | None = Field(default=None, gt=0)
    host_units_files: tuple[str, ...] = ()
    host_unit_journal_command: str = ""
    controller_tick_tail: int = Field(default=500, ge=3)
    controller_subject: str = "landing-controller"
    consecutive_refusals: int = Field(default=3, ge=2)
    lookback_hours: float = Field(default=6.0, gt=0)
    orchestrator_lane_pattern: str = r"^orchestrator-"
    alert_command: str = ""
    ledger_append_command: str = ""
    host: str = ""
    python_interpreter: str = ""


class ModelCauseAlarm(BaseModel):
    """One alarm delivered for one cause key."""

    model_config = ConfigDict(frozen=True)

    cause: str
    failure_class: str
    subject: str
    first_at: str
    kind: str
    orchestrator: str | None
    orchestrator_source: str = "none"
    delivered_to: tuple[str, ...]


class ModelCauseResolved(BaseModel):
    """One resolved row written for a cause, carrying the minutes it lasted."""

    model_config = ConfigDict(frozen=True)

    cause: str
    resolved_at: str
    lasted_minutes: int


class ModelAlarmGap(BaseModel):
    """A failure class the router cannot read from its sources, named instead of skipped."""

    model_config = ConfigDict(frozen=True)

    failure_class: str
    reason: str


class ModelFailureAlarmResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    alarms: tuple[ModelCauseAlarm, ...] = ()
    resolved: tuple[ModelCauseResolved, ...] = ()
    gaps: tuple[ModelAlarmGap, ...] = ()
    failures: tuple[str, ...] = ()
    rows_parsed: int = 0
    ticks_parsed: int = 0
    self_check_passed: bool = False
