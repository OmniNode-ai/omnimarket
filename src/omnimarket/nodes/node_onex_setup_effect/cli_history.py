# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Past delegated tasks, read only, and the words for measured times
(OMN-26620 AC32, AC33).

The history is the delegation store the runtime already writes
(``delegation.sqlite``, table ``delegation_events``). It is opened read only,
so a read never creates or changes it.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.tui_paste import has_mark
from omnimarket.projection.sqlite_metering_reader import default_metering_db_path

#: The newest tasks the list holds.
LIMIT = 500
#: The line the Claude Code plugin puts before the user's own message.
_USER_MESSAGE = "\nUser message:\n"
#: The same as a condition in SQL, for the tasks that did not come from there.
_TYPED_HERE = (
    " and instr(char(10) || prompt_text, char(10) || 'User message:' || char(10)) = 0"
)


@dataclass(frozen=True)
class PastTask:
    """One delegated task as it was recorded."""

    at: datetime | None
    prompt: str
    answer: str
    model: str
    ok: bool
    #: ``None`` when no saving was measured.
    saved_usd: float | None

    @property
    def asked(self) -> str:
        """The user's own words: the plugin sends recent conversation first and
        the message after a ``User message:`` line (the first line too, on a
        session's first prompt); a task without it is all asked."""
        _, marked, after = ("\n" + self.prompt).rpartition(_USER_MESSAGE)
        return (after if marked else self.prompt).strip()

    @property
    def title(self) -> str:
        lines = self.asked.splitlines()
        return lines[0] if lines else ""


class HistoryUnreadableError(Exception):
    """The history exists but could not be read."""


def history_path() -> Path:
    return default_metering_db_path()


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def customer_rows(conn: sqlite3.Connection) -> str:
    """SQL condition that leaves out model checks and probes (OMN-26620 AC56)."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(delegation_events)")}
    return "data_source is not 'experiment'" if "data_source" in columns else "1"


def read_history(
    path: Path | None = None, *, typed_here: bool = False
) -> tuple[PastTask, ...]:
    """The past tasks, newest first; none when there is no history yet. ``typed_here``
    leaves out what Claude Code asked."""
    store = path or history_path()
    if not store.is_file():
        return ()
    try:
        with closing(connect_existing_for_read(store)) as conn:
            rows = conn.execute(
                "select created_at, prompt_text, response_text, model_name,"
                " terminal_failure_cause, modelled_savings_usd, savings_measurement"
                " from delegation_events"
                " where coalesce(prompt_text, '') != ''"
                f" and {customer_rows(conn)}{_TYPED_HERE if typed_here else ''}"
                " order by created_at desc limit ?",
                (LIMIT,),
            ).fetchall()
    except sqlite3.Error as error:
        raise HistoryUnreadableError(str(error)) from error
    return tuple(
        PastTask(
            at=_when(at),
            prompt=str(prompt),
            answer=str(answer or ""),
            model=str(model or ""),
            ok=not cause,
            saved_usd=float(saved)
            if saved is not None and measurement == "measured"
            else None,
        )
        for at, prompt, answer, model, cause, saved, measurement in rows
    )


def earlier_tasks(before: datetime, most: int = 50) -> list[str]:
    """The last tasks typed in onex ``before`` then, the oldest first and each once
    (AC227). Left out is what the prompt could not send again as it was: a task of several
    lines, or one with the mark of a pasted text, which is not kept."""
    found = dict.fromkeys(
        task.asked
        for task in read_history(typed_here=True)
        if (task.at is None or task.at < before)
        and "\n" not in task.asked
        and not has_mark(task.asked)
    )
    return list(found)[:most][::-1]


def search(tasks: tuple[PastTask, ...], typed: str) -> tuple[PastTask, ...]:
    """The tasks whose first line or model holds every word typed."""
    words = typed.casefold().split()
    return tuple(
        task
        for task in tasks
        if all(word in f"{task.title} {task.model}".casefold() for word in words)
    )


def answered_words(duration_ms: int | None) -> str:
    """ "answered in 1.2 s", or nothing for a test whose time was not measured."""
    if duration_ms is None:
        return ""
    return tui_design().words["answered_in"].format(seconds=f"{duration_ms / 1000:.1f}")
