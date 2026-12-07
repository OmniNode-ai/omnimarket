# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 31 (AC143): "tasks today" is the person's day.

Seen: "tasks today" took the UTC date, so a person in New Zealand lost their
evening's tasks at 13:00 and one in California saw yesterday's until 16:00; it
also counted only the tasks that did not fail, so a day of failures said "0".

Failure modes:
  D31a  a task before the person's local midnight is counted (UTC date used).
  D31b  a task after the person's local midnight is not counted.
  D31c  failed tasks are left out of the count, or not shown at all.
  D31d  the failed part is not amber, or shows when nothing failed.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    start,
    text_in,
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run in the zone a test names; put the machine's own back after."""
    yield
    monkeypatch.undo()
    time.tzset()


def _use(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("TZ", name)
    time.tzset()


def _store(path: Path, rows: list[tuple[str, str | None]]) -> Path:
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "create table delegation_events (created_at text, prompt_text text,"
            " response_text text, model_name text, terminal_failure_cause text,"
            " modelled_savings_usd real, savings_measurement text,"
            " data_source text, delegated_by text, caller_lane text, cost_usd real)"
        )
        for at, cause in rows:
            db.execute(
                "insert into delegation_events values (?, 'p', 'r', 'm', ?, null,"
                " null, 'real', null, null, null)",
                (at, cause),
            )
        db.commit()
    return path


def _read(db: Path, now: datetime) -> ModelTuiUsage:
    return read_usage(db_path=db, tests_path=db.with_name("none.json"), now=now)


def test_a_new_zealand_evening_is_today_until_local_midnight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: None
) -> None:
    """Local midnight in Auckland (UTC+13) is 11:00 UTC the day before."""
    _use(monkeypatch, "Pacific/Auckland")
    db = _store(
        tmp_path / "d.sqlite",
        [
            ("2026-12-05T08:00:00+00:00", None),  # 21:00 on the 5th there: yesterday
            ("2026-12-05T11:30:00+00:00", None),  # 00:30 on the 6th: today
            ("2026-12-05T12:15:00+00:00", None),  # today
        ],
    )
    got = _read(db, datetime(2026, 12, 5, 13, 0, tzinfo=UTC))  # 02:00 on the 6th
    assert (got.handled_today, got.kept_today, got.failed_today) == (2, 0, 0)  # D31a


def test_a_california_afternoon_is_today_before_utc_midnight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: None
) -> None:
    """Local midnight in Los Angeles (UTC-8) is 08:00 UTC; at 03:00 UTC on the 6th
    it is still the 5th there."""
    _use(monkeypatch, "America/Los_Angeles")
    db = _store(
        tmp_path / "d.sqlite",
        [
            ("2026-12-05T07:00:00+00:00", None),  # 23:00 on the 4th: yesterday
            ("2026-12-05T20:00:00+00:00", None),  # noon on the 5th: today
            ("2026-12-06T01:00:00+00:00", None),  # 17:00 on the 5th: today
        ],
    )
    got = _read(db, datetime(2026, 12, 6, 3, 0, tzinfo=UTC))
    assert got.handled_today == 2  # D31b


def test_failures_are_counted_and_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: None
) -> None:
    _use(monkeypatch, "UTC")
    db = _store(
        tmp_path / "d.sqlite",
        [
            ("2026-12-05T09:00:00+00:00", None),
            ("2026-12-05T09:10:00+00:00", "returned_to_caller"),
            ("2026-12-05T09:20:00+00:00", "every_rung_failed"),
            ("2026-12-05T09:30:00+00:00", "every_rung_failed"),
            ("2026-12-05T09:40:00+00:00", "quality_bar_missed"),
        ],
    )
    got = _read(db, datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    assert (got.handled_today, got.kept_today, got.failed_today) == (1, 1, 3)  # D31c


def _usage_with(handled: int, kept: int, failed: int | None) -> ModelTuiUsage:
    return usage().model_copy(
        update={"handled_today": handled, "kept_today": kept, "failed_today": failed}
    )


def _title_row(the_app: OnexTui) -> str:
    return " ".join(text_in(the_app, one(the_app, "#page-title")).split())


async def test_the_strip_says_how_many_failed_in_amber() -> None:
    the_app = app(reading=lambda: _usage_with(1, 1, 3))
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        row = _title_row(the_app)
        assert "5 tasks today · 3 failed" in row, row  # D31c
        warning = Color.parse(str(the_app.current_theme.warning))
        strips = the_app.screen._compositor.render_strips()
        line = next(i for i, s in enumerate(strips) if "3 failed" in s.text)
        shown = strips[line].text
        at = shown.index("3 failed")
        colours = set()
        cell = 0
        for seg in strips[line]:
            if cell <= at < cell + len(seg.text) and seg.style and seg.style.color:
                colours.add(seg.style.color.get_truecolor())
            cell += len(seg.text)
        assert (warning.r, warning.g, warning.b) in {tuple(c) for c in colours}, colours


async def test_no_failures_no_failed_part() -> None:
    """D31d."""
    for failed in (0, None):
        the_app = app(reading=lambda failed=failed: _usage_with(8, 5, failed))
        async with the_app.run_test(size=(140, 40)) as pilot:
            await start(pilot)
            await command(pilot, "config")
            row = _title_row(the_app)
            assert "13 tasks today" in row, row
            assert "failed" not in row, row
