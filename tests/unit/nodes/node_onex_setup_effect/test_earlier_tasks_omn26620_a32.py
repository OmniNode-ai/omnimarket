# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The up key brings back the tasks of earlier days (OMN-26620 AC227).

Failure modes, listed before the code:

U1  after a new start the up key brings nothing back
U2  the order is wrong: the newest is not the first, or an older day comes before today
U3  more than 50 come back, one task comes several times, or a task of today twice
U4  a prompt of Claude Code comes back, with what the plugin put before it
U5  a task comes back broken: the first of its lines, or a mark without the text behind it
U6  no history, or one that cannot be read, ends in an error or takes away what was typed
U7  keys pressed while the history is read are lost, or write over what was typed since
U8  what was typed is gone after the up key, with nothing older or on the way back down
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_history
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _answered,
    _app,
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]

YESTERDAY = datetime.now(UTC) - timedelta(days=1)
BY_CLAUDE = "Earlier messages:\nHi\nUser message:\nyes, go on"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "delegation.sqlite"
    monkeypatch.setattr(cli_history, "history_path", lambda: path)
    return path


def _keep(store: Path, tasks: Iterable[str], at: datetime = YESTERDAY) -> None:
    """Store ``tasks``, the oldest first, a second between two of them."""
    with closing(sqlite3.connect(store)) as db, db:
        db.execute(
            "create table if not exists delegation_events (created_at text,"
            " prompt_text text, response_text text, model_name text,"
            " terminal_failure_cause text, data_source text,"
            " modelled_savings_usd real, savings_measurement text)"
        )
        db.executemany(
            "insert into delegation_events values (?,?,'Yes.','m',null,'real',null,'')",
            [
                ((at + timedelta(seconds=n)).isoformat(), task)
                for n, task in enumerate(tasks)
            ],
        )


def _prompt(pilot: Pilot[int]) -> str:
    return str(pilot.app.screen.query_one("#prompt").value)


async def _press(pilot: Pilot[int], key: str, then: str) -> None:
    await pilot.press(key)
    assert await until(pilot, lambda: _prompt(pilot) == then), (then, _prompt(pilot))


async def test_ac227_up_walks_from_today_into_earlier_days(
    models: _Models, store: Path
) -> None:
    """U1, U2, U3."""
    _keep(store, ["the oldest", "asked twice", "in between", "asked twice"])
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, "of today")
        # onex keeps it at once, before the up key is pressed for the first time.
        _keep(store, ["of today"], datetime.now(UTC))
        for task in ("of today", "asked twice", "in between", "the oldest"):
            await _press(pilot, "up", task)
        await pilot.press("up")
        await settle(pilot)
        assert _prompt(pilot) == "the oldest"
        for task in ("in between", "asked twice", "of today", ""):
            await _press(pilot, "down", task)


async def test_ac227_the_first_press_after_a_new_start(
    models: _Models, store: Path
) -> None:
    """U1, U3: also with no task of today, and never more than 50."""
    _keep(store, [f"task {n}" for n in range(1, 61)])
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        for n in range(60, 10, -1):
            await _press(pilot, "up", f"task {n}")
        await pilot.press("up")
        await settle(pilot)
        assert _prompt(pilot) == "task 11"
        await _press(pilot, "enter", "")
        assert await until(pilot, lambda: bool(models.sent))
    assert models.sent[0][1] == "task 11"


async def test_ac227_only_whole_tasks_typed_in_onex_come_back(
    models: _Models, store: Path
) -> None:
    """U4, U5."""
    _keep(
        store,
        [
            "the only whole one",
            BY_CLAUDE,
            "User message:\nhello",
            "one line\nand another",
            "Explain [pasted 5 lines]",
            "Compare [pasted 1,204 characters #2] with this",
        ],
    )
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _press(pilot, "up", "the only whole one")
        await pilot.press("up")
        await settle(pilot)
        assert _prompt(pilot) == "the only whole one"
        await _press(pilot, "down", "")


@pytest.mark.parametrize("why", ["there is none", "it is damaged"])
async def test_ac227_without_a_history_today_still_comes_back(
    models: _Models, store: Path, why: str
) -> None:
    """U6."""
    if why == "it is damaged":
        store.write_bytes(b"this is no database " * 400)
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await pilot.press(*"half")
        await pilot.press("up")
        await settle(pilot, 6)
        assert _prompt(pilot) == "half"
        pilot.app.screen.query_one("#prompt").value = ""
        await _answered(pilot, models, "of today")
        await _press(pilot, "up", "of today")
        await _press(pilot, "down", "")
        assert "Error" not in screen_text(pilot.app)
        assert not [n for n in pilot.app._notifications if n.severity == "error"]


async def test_ac227_keys_pressed_while_it_is_read(
    models: _Models, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U7."""
    _keep(store, ["third", "second", "first"])
    go_on, read = threading.Event(), cli_history.read_history

    def slowly(**named: object) -> object:
        assert go_on.wait(30)
        return read(**named)

    monkeypatch.setattr(cli_history, "read_history", slowly)
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await pilot.press("up", "up", "up", "down")
        assert _prompt(pilot) == ""
        go_on.set()
        assert await until(pilot, lambda: _prompt(pilot) == "second"), _prompt(pilot)


async def test_ac227_what_is_typed_meanwhile_stays(
    models: _Models, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U7."""
    _keep(store, ["first"])
    go_on, over, read = threading.Event(), threading.Event(), cli_history.read_history

    def slowly(**named: object) -> object:
        try:
            assert go_on.wait(30)
            return read(**named)
        finally:
            over.set()

    monkeypatch.setattr(cli_history, "read_history", slowly)
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await pilot.press("up", *"new")
        go_on.set()
        assert await until(pilot, over.is_set)
        await settle(pilot, 6)
        assert _prompt(pilot) == "new"
        await _press(pilot, "up", "first")


async def test_ac227_what_was_typed_waits_below_the_earlier_tasks(
    models: _Models, store: Path
) -> None:
    """U8: also words typed over a task that came back."""
    _keep(store, ["older", "newer"])
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await pilot.press(*"half")
        for key, then in [("up", "newer"), ("up", "older"), ("down", "newer")]:
            await _press(pilot, key, then)
        await _press(pilot, "down", "half")
        await _press(pilot, "up", "newer")
        await pilot.press("ctrl+u", *"new")
        await _press(pilot, "up", "older")
        await _press(pilot, "down", "newer")
        await _press(pilot, "down", "new")
        await _press(pilot, "enter", "")
        assert await until(pilot, lambda: bool(models.sent))
    assert models.sent[0][1] == "new"


async def test_ac227_with_nothing_older_what_was_typed_stays(
    models: _Models, store: Path
) -> None:
    """U8: down put the offered task into the prompt, and it was typed over."""
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        pilot.app._offered_example = lambda: "Explain @app.py"
        await _press(pilot, "down", "Explain @app.py")
        await pilot.press("ctrl+u", *"mine")
        for key in ("up", "up", "down"):
            await pilot.press(key)
            await settle(pilot, 3)
            assert _prompt(pilot) == "mine", key


async def test_ac227_after_typing_over_the_offered_task_one_press_goes_back(
    models: _Models, store: Path
) -> None:
    """U8: the offered task stands below what is typed, and no key leads there now."""
    _keep(store, ["older"])
    async with _app(models).run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        pilot.app._offered_example = lambda: "Explain @app.py"
        await _press(pilot, "down", "Explain @app.py")
        await pilot.press("ctrl+u", *"mine")
        await _press(pilot, "up", "older")
        await _press(pilot, "down", "mine")
