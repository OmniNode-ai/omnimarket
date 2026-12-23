# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two conditions of a lab that wrote a row and reached nobody: failed units on a host, an unbacked daily backup (OMN-26619).

A failed timer run wrote one exception row on its own host, and the daily backup check wrote ``alert=raised`` to the ledger every
hour. Neither sent a message. One alarm names the host and lists its failed units, so it is one message for the host and never one
per unit or per run; the backup alarm reads the check's newest row.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.models.silent_failure_alarm.model_daily_backup_alarm import (
    ModelDailyBackupResult,
)
from omnimarket.models.silent_failure_alarm.model_failed_units_alarm import (
    ModelFailedUnitsResult,
)
from omnimarket.models.silent_failure_alarm.ticket_cell import ticket_cell

from .alarm_io import one_line

#: One class per host: the name carries the host, so one host's open alarm never holds another's back.
FAILED_UNITS = "failed-units"
DAILY_BACKUP = "daily-backup"
_BACKUP_LANE = "ledger-daily-snapshot"
_LANE = "silent-failure-alarm"
_UNITS_FIX = "read journalctl --user -u <unit> on the host, fix the cause, then run the unit once"
_BACKUP_FIX = "read journalctl --user -u onex-work-ledger-daily-freshness on the backup host and repair the named store"
_LISTED = 8


def read_failed_units(
    command: Sequence[str] | None, timeout_seconds: int
) -> tuple[tuple[str, ...] | None, str]:
    """This host's failed service units by name, or why they could not be read. No command reads nothing."""
    if not command:
        return None, ""
    try:
        done = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, one_line(exc, "unit list command could not run")
    if done.returncode != 0:
        return None, one_line(done.stderr, f"exit {done.returncode}")
    cells = (line.lstrip("\u25cf* ").split() for line in done.stdout.splitlines())
    return tuple(each[0] for each in cells if each), ""


def decide_failed_units(
    host: str, units: tuple[str, ...] | None, ticket: str | None
) -> ModelFailedUnitsResult:
    """LIVE, FAILED or UNKNOWN; only FAILED raises."""
    if units is None:
        return ModelFailedUnitsResult(alarm=False, state="UNKNOWN")
    if not units:
        return ModelFailedUnitsResult(alarm=False, state="LIVE")
    names = sorted(units)
    listed = ", ".join(names[:_LISTED])
    if len(names) > _LISTED:
        listed += f" and {len(names) - _LISTED} more"
    finding = f"{host}: {len(names)} failed service unit(s): {listed}"
    cells = (
        f"FRICTION | lane={_LANE} | {ticket_cell(ticket)} | actor=launchd:{_LANE} | "
        f"class={FAILED_UNITS}-{host} | units={len(names)} | "
        f"cost=est ~60 minutes of the jobs those units run | {finding}; fix: {_UNITS_FIX}"
    )
    return ModelFailedUnitsResult(
        alarm=True,
        state="FAILED",
        friction_cells=cells,
        alert_text=f"FAILED UNITS {finding}; fix: {_UNITS_FIX}",
    )


def decide_daily_backup(
    ledger_text: str, window_hours: int, ticket: str | None
) -> ModelDailyBackupResult:
    """BACKED, UNBACKED or UNKNOWN from the newest check row; a window with no check row is raised."""
    newest: tuple[str, str, str, str] | None = None
    for line in ledger_text.splitlines():
        if _BACKUP_LANE not in line:
            continue
        row = parse_row(line)
        if row is None or row.row_type != "STATUS":
            continue
        alert = row.value("alert")
        if row.token("lane") != _BACKUP_LANE or not alert:
            continue
        if newest is None or line[:20] >= newest[0]:
            newest = (
                line[:20],
                alert,
                row.value("outcome") or "",
                row.value("stores") or "",
            )
    if newest is None:
        finding = f"no daily backup check row in the last {window_hours} hours"
    elif newest[1] == "raised":
        finding = f"the daily backup check reads {newest[2] or 'an alert'}"
        if newest[3]:
            finding += f" ({newest[3]})"
    else:
        return ModelDailyBackupResult(alarm=False, state="BACKED")
    cells = (
        f"FRICTION | lane={_LANE} | {ticket_cell(ticket)} | actor=launchd:{_LANE} | "
        f"class={DAILY_BACKUP} | cost=est ~1440 minutes of records a loss would take | {finding}; fix: {_BACKUP_FIX}"
    )
    return ModelDailyBackupResult(
        alarm=True,
        state="UNKNOWN" if newest is None else "UNBACKED",
        friction_cells=cells,
        alert_text=f"DAILY BACKUP {finding}; fix: {_BACKUP_FIX}",
    )
