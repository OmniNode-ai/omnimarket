# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC32 (OMN-26620): /resume reads the task history; it never runs a task again.

Failure modes:
  RS1  tasks are listed oldest first.
  RS2  typing does not narrow the list.
  RS3  Enter runs the task again, or shows no answer.
  RS4  a missing or unreadable history raises, or shows its path or error.
"""

from __future__ import annotations

import contextlib
import inspect
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    one,
    panels,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.tabs_redesign_support import (
    assert_no_raw,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZES = [(140, 40), (80, 24)]
#: (time, first line, second line, answer), stored oldest first.
TASKS = (
    ("2026-12-02T09:04:00+00:00", "rename variables", "in the parser", "done: a"),
    ("2026-12-03T13:05:00+00:00", "explain a regex", "please", "done: bravo"),
    ("2026-12-04T16:38:00+00:00", "add a function", "and its check", "done: charlie"),
)


def _history(path: Path) -> Path:
    with sqlite3.connect(path) as db:
        db.execute(
            "create table delegation_events (correlation_id text, created_at text,"
            " prompt_text text, response_text text, model_name text,"
            " delegated_to text, terminal_failure_cause text, data_source text,"
            " modelled_savings_usd real, savings_measurement text)"
        )
        for number, (at, first, second, answer) in enumerate(TASKS):
            db.execute(
                "insert into delegation_events values (?,?,?,?,?,?,?,?,?,?)",
                (
                    f"run-{number}",
                    at,
                    f"{first}\n{second}",
                    answer,
                    "Qwen3.8-27B",
                    "local",
                    None,
                    "real",
                    0.08,
                    "measured",
                ),
            )
    return path


@contextlib.contextmanager
def _utc_time() -> Iterator[None]:
    """The process in UTC, and in its own zone again afterwards."""
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("TZ", "UTC")
            time.tzset()
            yield
    finally:
        time.tzset()  # restoring the variable alone leaves the process in UTC


@pytest.fixture
def history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # The times are shown in local time: pin it for the assertions.
    with _utc_time():
        path = tmp_path / "onex" / "delegation.sqlite"
        path.parent.mkdir()
        _point_at(monkeypatch, path)
        yield _history(path)


def test_the_history_fixture_gives_the_zone_back(tmp_path: Path) -> None:
    """The zone the history fixture pins does not outlast it: a later test in
    the same process reads its own local time. The fixture itself is run and
    torn down here, as pytest does it: its teardown, then its monkeypatch's."""
    try:
        with pytest.MonkeyPatch.context() as zone:
            zone.setenv("TZ", "Asia/Kolkata")
            time.tzset()
            with pytest.MonkeyPatch.context() as patch:
                made = inspect.unwrap(history)(tmp_path, patch)
                if inspect.isgenerator(made):
                    next(made)
                assert time.timezone == 0, time.tzname
                if inspect.isgenerator(made):
                    assert next(made, None) is None
            assert time.timezone == -19800, time.tzname
    finally:
        time.tzset()


def _point_at(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    try:
        from omnimarket.nodes.node_onex_setup_effect import cli_history
    except ImportError:  # a build without /resume: the tests fail on the screen
        return
    monkeypatch.setattr(cli_history, "history_path", lambda: path)


def _rows(the_app: OnexTui) -> list[str]:
    shown = text_in(the_app, one(the_app, "#resume-list"))
    return [line for line in shown.splitlines() if line.strip()]


def _titles(lines: list[str]) -> list[str]:
    return [title for line in lines for _, title, _, _ in TASKS if title in line]


@pytest.mark.parametrize("size", SIZES)
async def test_resume_lists_newest_first(size: tuple[int, int], history: Path) -> None:
    """RS1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        assert "Past tasks" in panels(the_app), list(panels(the_app))
        lines = _rows(the_app)
        assert _titles(lines) == [
            "add a function",
            "explain a regex",
            "rename variables",
        ], lines
        newest = next(line for line in lines if "add a function" in line)
        assert "16:38" in newest, newest
        assert "and its check" not in newest, newest
        if size[0] >= 100:
            assert "Qwen3.8-27B" in newest, newest
            assert "$0.08" in newest, newest


@pytest.mark.parametrize("size", SIZES)
async def test_resume_search_narrows(size: tuple[int, int], history: Path) -> None:
    """RS2."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        for key in "regex":
            await pilot.press(key)
        await settle(pilot)
        assert _titles(_rows(the_app)) == ["explain a regex"], _rows(the_app)


@pytest.mark.parametrize("size", SIZES)
async def test_resume_opens_task_card(size: tuple[int, int], history: Path) -> None:
    """RS3: the answer in a card; no delegate command runs."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        await pilot.press("enter")
        await settle(pilot, 10)
        card = one(the_app, "#resume-card")
        shown = text_in(the_app, card)
        assert "add a function" in shown, shown
        assert "done: charlie" in shown, shown
        assert not [c for c in backend.calls if c[0] == "delegate"], backend.calls


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("state", ["missing", "unreadable"])
async def test_resume_missing_history_is_plain(
    state: str,
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RS4 (AC9)."""
    path = tmp_path / "onex" / "keys.json"
    path.parent.mkdir()
    if state == "unreadable":
        path.write_bytes(b"this is not a database" * 100)
    _point_at(monkeypatch, path)
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        shown = " ".join(screen_text(the_app).split())
        if state == "missing":
            assert "No past tasks yet" in shown, shown
            assert not path.exists(), "a read created the store"
        else:
            assert "Could not read your past tasks" in shown, shown
            assert "/doctor" in shown, shown
        assert_no_raw(screen_text(the_app), tmp_path)
