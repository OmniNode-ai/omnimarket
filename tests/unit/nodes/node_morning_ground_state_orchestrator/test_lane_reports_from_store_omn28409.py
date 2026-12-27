# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""lane_reports_index answers from the work-ledger store, never the live ledger file (OMN-28409).

The last 7 days of rows come from ``ctx.rows_reader``; older rows come from the archive rolls, and from
the store where the rolls do not yet hold them. A read the store refuses is raised, so the section is unread, never empty.
"""

from __future__ import annotations

import io
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools import local_reads
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.base import (
    ModelNoInput,
)
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.context import (
    ModelMorningToolContext,
)

pytestmark = pytest.mark.unit


def _stamp(days_ago: float = 0.01) -> str:
    moment = datetime.now(UTC) - timedelta(days=days_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Rows:
    def __init__(self, *rows: str) -> None:
        self.rows = rows
        self.since: list[datetime] = []
        self.asked: list[dict[str, Any]] = []

    def __call__(self, reader: str, since: datetime, **narrow: Any) -> tuple[str, ...]:
        self.since.append(since)
        self.asked.append(narrow)
        return self.rows


def _refuse(*_: object, **__: object) -> tuple[str, ...]:
    raise LedgerRowsUnreadableError("the rows loader exited 69")


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The live ledger path (no file); reading exactly that path fails the test."""
    path = tmp_path / "ledger" / "rows.md"
    path.parent.mkdir()
    real_open = io.open

    def guarded(file: Any, *args: Any, **kwargs: Any) -> Any:
        mode = args[0] if args else kwargs.get("mode", "r")
        if str(file) == str(path) and "w" not in mode:
            raise AssertionError(f"the live ledger file was opened: {file}")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", guarded)
    monkeypatch.setattr("builtins.open", guarded)
    return path


def _index(
    ledger: Path, rows: Callable[..., tuple[str, ...]], *reports: tuple[str, float]
) -> dict[str, Any]:
    """Run the tool over report files given as (lane, age in days)."""
    folder = ledger.parent.parent / "reports"
    folder.mkdir(exist_ok=True)
    for lane, age_days in reports:
        report = folder / f"{lane}.md"
        report.write_text("r")
        then = time.time() - age_days * 86400
        os.utime(report, (then, then))
    ctx = ModelMorningToolContext.model_construct(
        ledger_path=ledger, rows_reader=rows, places={"reports_dir": folder}
    )
    return local_reads.lane_reports_index(ctx, ModelNoInput())


def _lanes(result: dict[str, Any], key: str) -> list[str]:
    return sorted(row["lane"] for row in result[key])


def _roll(ledger: Path, *lines: str) -> str:
    archive = ledger.parent / "archive"
    archive.mkdir(exist_ok=True)
    roll = archive / "ROLLING_WORK_LEDGER_2026-01-01-split.md"
    roll.write_text("".join(f"{line}\n" for line in lines))
    return roll.name


@pytest.mark.parametrize("kind", ["TERMINAL", "CLOSEOUT"])
def test_the_store_closes_a_lane_with_no_live_ledger_file(
    ledger: Path, kind: str
) -> None:
    rows = Rows(f"{_stamp()} | {kind} | lane=done-lane | done")
    result = _index(ledger, rows, ("done-lane", 0.1), ("open-lane", 0.1))
    assert _lanes(result, "unclosed") == ["open-lane"]
    if kind == "TERMINAL":
        assert result["positive_control"]["lane"] == "done-lane"
        assert result["positive_control"]["ledger"] == local_reads.STORE_SOURCE


def test_a_stale_live_ledger_file_is_never_opened_and_closes_nothing(
    ledger: Path,
) -> None:
    ledger.write_bytes(f"{_stamp()} | TERMINAL | lane=open-lane | x\n".encode())
    result = _index(ledger, Rows(), ("open-lane", 0.1))
    assert _lanes(result, "unclosed") == ["open-lane"]
    assert ledger.name not in result["ledger_files_searched"]


def test_the_store_is_read_for_the_last_seven_days_and_names_lanes(
    ledger: Path,
) -> None:
    rows = Rows(f"{_stamp(6)} | STATUS | lane=named-lane | working")
    result = _index(ledger, rows, ("named-lane", 8), ("lost-lane", 8))
    assert _lanes(result, "orphaned") == ["lost-lane"]
    expected = datetime.now(UTC) - timedelta(days=7)
    assert abs((rows.since[0] - expected).total_seconds()) < 60
    assert rows.asked[0] == {}


def test_archive_rolls_answer_for_rows_older_than_the_store_window(
    ledger: Path,
) -> None:
    roll = _roll(ledger, f"{_stamp(20)} | TERMINAL | lane=old-lane | done")
    result = _index(ledger, Rows(), ("old-lane", 9), ("lost-lane", 9))
    assert _lanes(result, "orphaned") == ["lost-lane"]
    assert roll in result["ledger_files_searched"]
    assert result["positive_control"]["ledger"] == roll


def test_archive_rows_inside_the_store_window_are_not_used(ledger: Path) -> None:
    _roll(ledger, f"{_stamp(1)} | TERMINAL | lane=fresh-lane | done")
    result = _index(ledger, Rows(), ("fresh-lane", 0.1))
    assert _lanes(result, "unclosed") == ["fresh-lane"]


def test_rows_newer_than_the_rolls_come_from_the_store(ledger: Path) -> None:
    rolled = _stamp(40)
    _roll(ledger, f"{rolled} | STATUS | lane=other-lane | x")
    gap_row = f"{_stamp(20)} | CLAIM | lane=gap-lane | x"

    def store(
        reader: str, since: datetime, until: datetime | None = None, **narrow: Any
    ) -> tuple[str, ...]:
        if until is None:
            return ()
        assert since.strftime("%Y-%m-%dT%H:%M:%SZ") == rolled
        assert narrow == {"kinds": ("CLAIM", "TERMINAL", "CLOSEOUT")}
        return (gap_row,)

    result = _index(ledger, store, ("gap-lane", 19), ("lost-lane", 19))
    assert _lanes(result, "orphaned") == ["lost-lane"]


def test_a_refused_store_read_is_unread_and_never_an_empty_section(
    ledger: Path,
) -> None:
    with pytest.raises(LedgerRowsUnreadableError):
        _index(ledger, _refuse, ("open-lane", 0.1))
