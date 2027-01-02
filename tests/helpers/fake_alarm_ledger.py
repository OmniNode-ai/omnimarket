# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stand-in for the bus the silent failure alarm reads and appends its ledger rows over.

The alarm reads its window of rows through the rows loader node and appends each row through the append
node. A test gives it this file-backed fake instead: the rows it reads are the lines of one fixture file
and an append adds one line to it, so a test can seed rows before a tick and read what the tick wrote.
A fixture file that does not exist is an unreadable window, the same as the loader answering that it
could not read.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError

LEDGER_FIXTURE_NAME = "ledger.md"


class FileBackedAlarmLedger:
    def __init__(self, path: Path, *, append_ok: bool = True) -> None:
        self.path = path
        self.append_ok = append_ok
        self.appended: list[str] = []
        self.windows: list[int] = []

    def read_rows(self, window_hours: int) -> str:
        self.windows.append(window_hours)
        if not self.path.is_file():
            raise LedgerRowsUnreadableError("the rows loader answered no rows")
        return self.path.read_text(encoding="utf-8")

    def read_range(self, since: datetime, until: datetime, kind: str) -> str:
        if not self.path.is_file():
            raise LedgerRowsUnreadableError("the rows loader answered no rows")
        return self.path.read_text(encoding="utf-8")

    def append(self, row: str) -> tuple[bool, str]:
        if not self.append_ok:
            return False, "append refused"
        self.appended.append(row)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(row + "\n")
        return True, "appended"


def install_alarm_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the alarm's default ledger the fixture file ``<registry_root>/ledger.md`` of its options."""
    from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
        HandlerSilentFailureAlarm,
    )
    from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
        ModelSilentFailureAlarmOptions,
    )

    original = HandlerSilentFailureAlarm.__init__

    def init(
        self: HandlerSilentFailureAlarm, options: Any = None, **kwargs: Any
    ) -> None:
        options = options or ModelSilentFailureAlarmOptions.from_environment()
        if kwargs.get("ledger") is None:
            kwargs["ledger"] = FileBackedAlarmLedger(
                options.registry_root / LEDGER_FIXTURE_NAME
            )
        original(self, options, **kwargs)

    monkeypatch.setattr(HandlerSilentFailureAlarm, "__init__", init)


def install_child_ledger(monkeypatch: pytest.MonkeyPatch, directory: Path) -> Path:
    """Point the detached dispatch child's ledger command at a stand-in that appends each row to a file.

    The child is a separate process, so the in-process fake above cannot reach it; it appends through the
    bus command named by ``ONEX_WORK_LEDGER_COMMAND`` like the alarm's real ledger, and the child inherits
    this environment.
    The stand-in reads the whole row before it opens the file: ``open(...).write(sys.stdin.read())``
    would create the file first and leave it empty until the child had sent the row. Read it with
    ``wait_for_child_rows``, which also waits past the moment between that open and the write.
    Returns the file the child's rows land in.
    """
    import sys

    rows = directory / "child-ledger.md"
    script = directory / "child_ledger_append.py"
    script.write_text(
        "import sys\n"
        "row = sys.stdin.read().rstrip('\\n') + '\\n'\n"
        f"open({str(rows)!r}, 'a', encoding='utf-8').write(row)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_WORK_LEDGER_COMMAND", f"{sys.executable} {script}")
    return rows


def wait_for_child_rows(rows: Path, timeout_s: float = 20.0) -> str:
    """The child ledger file's text once it holds a whole row; what it holds at the deadline otherwise.

    The file existing is not the row being in it: the stand-in creates it before its write lands.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        text = rows.read_text(encoding="utf-8") if rows.is_file() else ""
        if text.endswith("\n") or time.monotonic() >= deadline:
            return text
        time.sleep(0.05)
