# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update opens one window in the centre that does everything (OMN-26620 AC231 to AC234).

Driven as a person does it: /update typed at the prompt, keys, and what the screen shows. Only
the updater is a stand-in, which loads and installs nothing.

The tests that the recorded proofs of AC228 name stand in test_tui_update_command_omn25070.py
(the step and the time, esc and ctrl+c) and in test_tui_sign_in_typed_update_omn25070.py (why it
takes long).

Failure modes, listed before the code:
W1  The window is missing, not in the centre, or cut at 60x22, 80x24, 100x30 or 130x38; in a
    smaller one its sentence or its buttons are out of reach.
W2  Nothing is said while the package index is read, or esc does not close the window then.
W3  Something is loaded before "Update now", or after "Later" or esc.
W4  A size, a speed or a time is shown that nobody knows, such as where uv loads the files.
W5  The bar goes back; the bytes, the speed or the time left are wrong; a slow load, or one
    that stands still, is not said.
W6  "Work on" stops the update; a second /update begins a second one; the one line does not
    follow the update, or keeps the colours of the theme before.
W7  A key of the window lands in the prompt, or a task that was typed is lost.
W8  Stop, esc or ctrl+c closes onex, or the update goes on behind it; an older note on the
    screen takes the esc; "Try again" does not go on.
W9  An enter meant for the state before answers a question that has just appeared.
W10 The new onex takes its place while the onex TUI is still open: a page that is opened then
    comes from the new version.
W11 A restart ends a running task, of this window or of another one; it closes an open page.
W12 After "Later" the new version is not used when onex is closed; quitting hangs, or changes
    the files under a task that still runs.
W13 What went wrong is not said in plain words, or not that the installed onex still works; there
    is no way out; or an error that nobody foresaw leaves the window waiting for ever.
W14 An onex that pip installed shows a wrong command, "Copy the line" copies nothing, and a
    developer copy shows a button for a command that it does not have.
W15 Opened over the first screen, other commands run behind it, or its sign-in link is lost;
    opened from a page, that page does not come back.
W16 /quit, or a closed terminal, leaves the load running.
W17 "Switch now" asks a second time, or a version that is loaded already is offered as if it had
    to be loaded.
W18 A window that is just closing is drawn, and onex breaks down.
W19 After the restart the page, the answers or the typed text are gone: after "Restart now" on a
    page, or after the task that the restart waited for.
W20 The old onex starts again, for a task of another window kept its files, and nothing says so.
W21 An update that waits for the answer "took" longer and longer.
W22 The update ends while the window draws, and enter closes the window instead of trying again.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.errors.model_onex_error import ModelOnexError
from rich.console import Console
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.handlers.cli_failure import say
from omnimarket.models.onex_update import EnumOnexUpdateStatus
from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_update
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    OnexUpdateRefusedError,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
    toasts,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    MB,
    NEW,
    NEWS,
    OLD,
    Updater,
    by_uv,
    listing,
    loading,
    ready,
    together,
    updater,
)

__all__ = ["offline", "updater"]  # shared fixtures

pytestmark = pytest.mark.unit

SIZES = ((60, 22), (80, 24), (100, 30), (130, 38))
KEEPS = f"onex {OLD} keeps working until the new one is ready."
WORKS = f"onex {OLD} still works."


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "_version", lambda: OLD, raising=False)


class Working(Backend):
    """A model that answers when the test lets it."""

    def __init__(self) -> None:
        super().__init__()
        self.answers = threading.Event()

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] != ("delegate",):
            return await super().capture(argv, stdin)
        while not self.answers.is_set():
            await asyncio.sleep(0.02)
        result = {
            "response": "There are 7.",
            "model_name": "house-model:8b",
            "provider": "127.0.0.1:11434",
        }
        return 0, json.dumps({"status": "success", "result": result}), ""


def _box(the_app: OnexTui) -> str:
    """The window's words, without its frame, on one line."""
    area = the_app.screen.query_one("#u-box").region
    rows = screen_text(the_app).split("\n")[area.y : area.bottom]
    inside = " ".join(row.ljust(area.right)[area.x : area.right] for row in rows)
    return " ".join(re.sub("[│╭╮╰╯─]", " ", inside).split())


def _open(the_app: OnexTui) -> bool:
    return isinstance(the_app.screen, cli_tui.UpdateWindow)


async def _update(pilot: Pilot[int]) -> OnexTui:
    """Type /update, and the window is there."""
    made = pilot.app
    assert isinstance(made, OnexTui)
    await command(pilot, "update")
    assert await until(pilot, lambda: _open(made)), screen_text(made)
    return made


async def _shows(pilot: Pilot[int], *words: str) -> None:
    """The window says all of this, whole and without scrolling."""
    made = pilot.app
    assert isinstance(made, OnexTui)

    def there() -> bool:
        return _open(made) and all(word in _box(made) for word in words)

    if not await until(pilot, there):
        shown = _box(made) if _open(made) else screen_text(made)
        missing = [word for word in words if word not in shown]
        raise AssertionError(f"not there: {missing}\n{screen_text(made)}")
    width, height = made.size
    area = made.screen.query_one("#u-box").region
    assert area.x >= 0
    assert area.right <= width
    assert area.y >= 0
    assert area.bottom <= height


async def _press(pilot: Pilot[int], *keys: str) -> None:
    """Keys of a person who has read what is there."""
    await pilot.pause(0.5)
    await pilot.press(*keys)


async def _running(pilot: Pilot[int], updater: Updater) -> OnexTui:
    """An update that has loaded 21 of 33 MB."""
    made = await _update(pilot)
    await _shows(pilot, "Update now")
    await _press(pilot, "enter")
    updater.say(listing(1), loading(21))
    await _shows(pilot, "21 of 33 MB")
    return made


async def _ready(pilot: Pilot[int], updater: Updater) -> OnexTui:
    made = await _running(pilot, updater)
    updater.say(together(), ready())
    await _shows(pilot, f"onex {NEW} is ready.")
    return made


def _line(the_app: OnexTui, words: str) -> str:
    """The one line of the screen that holds these words; empty without one."""
    return next((x for x in screen_text(the_app).split("\n") if words in x), "")


def _use(
    monkeypatch: pytest.MonkeyPatch, use: Callable[[Pilot[int]], Awaitable[object]]
) -> None:
    """Have ``onex`` open the real TUI without a terminal, and ``use`` it."""

    def run(self: OnexTui) -> object:
        # A note stays for 3 seconds; a busy computer may look only after them.
        self._toasts._seconds = dict.fromkeys(self._toasts._seconds, 60.0)

        async def through() -> None:
            async with self.run_test(size=(100, 30), notifications=True) as pilot:
                await use(pilot)

        asyncio.run(through())
        return self.return_value

    monkeypatch.setattr(OnexTui, "run", run)


def _onex(monkeypatch: pytest.MonkeyPatch, updater: Updater) -> list[tuple[str, int]]:
    """Run ``onex``. What was started in its place, and how often the new onex had taken
    the place of the old one by then."""
    started: list[tuple[str, int]] = []

    def execv(path: str, argv: list[str]) -> None:
        started.append((" ".join(argv), updater.switched))

    monkeypatch.setattr(os, "execv", execv)
    monkeypatch.setattr(sys, "argv", ["/tools/bin/onex", "tui"])
    assert cli_tui.tui_command.callback is not None
    cli_tui.tui_command.callback()
    return started


# W1, W2, W5: every state, in every window


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
async def test_ac232_every_step_of_an_update_is_whole_in_the_centre(
    updater: Updater, size: tuple[int, int]
) -> None:
    updater.answers.clear()
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(
            pilot,
            "Update onex",
            "Looking for a new version…",
            f"This onex is {OLD}.",
            "esc close",
        )
        looks = f"Looking for a new version… This onex is {OLD}."
        assert _box(made) == f"Update onex {looks} esc close"  # there is no button yet
        area = made.screen.query_one("#u-box").region
        assert abs(area.x - (size[0] - area.right)) <= 1
        assert abs(area.y - (size[1] - area.bottom)) <= 1
        assert "│" in screen_text(made)

        updater.answers.set()
        await _shows(
            pilot,
            f"onex {OLD} → {NEW}",
            "released today",
            "What is new",
            *NEWS,
            "33 MB to load",
            "about 10 seconds on your connection",
            "Your settings, keys and login stay.",
            "Update now",
            "Later",
            "←→ choose · enter · esc later",
        )
        await _press(pilot, "enter")
        updater.say(listing(1), loading(21))
        await _shows(
            pilot,
            "✓ Read the exact list of parts",
            "● Load",
            "21 of 33 MB · 4.1 MB/s",
            "○ Put together and check",
            f"○ Switch to {NEW}",
            "60%",
            "9 seconds left",
            KEEPS,
            "Work on",
            "Stop",
            "w work on, the update goes on · esc stop",
        )
        updater.say(loading(22, seconds=40, speed=0.1, left=110))
        await _shows(
            pilot,
            "about 2 minutes left",
            "Your connection is slow right now (0.1 MB per second).",
            "You can work on. onex tells you when it is ready.",
        )
        updater.say(together(60))
        await _shows(pilot, "✓ Load", "● Put together and check", "a few more seconds")
        updater.say(ready(72))
        await _shows(
            pilot,
            f"✓ onex {NEW} is ready.",
            "took 1:12",
            "Restart to use it. Your page and your tasks come back.",
            "Restart now",
            "Later",
            "enter restart · esc later",
        )
        updater.other_task = True
        await _shows(
            pilot,
            "A task is still running in another window. onex can restart when it is done.",
            "Restart when it is done",
            "Later",
        )


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
async def test_ac232_every_answer_without_an_update_is_whole_in_the_centre(
    updater: Updater, size: tuple[int, int]
) -> None:
    pip = "pip install --upgrade omninode-onex"
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)

        async def look(*words: str) -> None:
            await _update(pilot)
            await _shows(pilot, *words)
            area = made.screen.query_one("#u-box").region
            assert abs(area.x - (size[0] - area.right)) <= 1
            assert abs(area.y - (size[1] - area.bottom)) <= 1
            await _press(pilot, "escape")
            assert await until(pilot, lambda: not _open(made))

        updater.refused = [
            ModelOnexError(
                "The files of onex 0.0.11 cannot be reached. Is this computer online? A "
                f"company network may block them. {WORKS}"
            )
        ]
        await look(
            "The files of onex 0.0.11 cannot be reached.",
            "Is this computer online?",
            WORKS,
            "Try again",
            "Close",
            "enter try again · esc close",
        )
        updater.refused = [
            OnexUpdateRefusedError(
                f"This onex still works. It was installed with pip, so pip has to update it: {pip}",
                command=pip,
            )
        ]
        await look(
            "This onex still works. It was installed with pip, so pip has to update it:",
            pip,
            "Copy the line",
            "Close",
            "enter copy · esc close",
        )
        updater.status = EnumOnexUpdateStatus.AHEAD
        await look(f"onex {NEW} is newer than {OLD}", "Close")
        updater.status = EnumOnexUpdateStatus.CURRENT
        await look(f"✓ onex {NEW} is the newest version.", "Looked just now.", "Close")
        assert updater.applied == 0


@pytest.mark.parametrize("size", [(50, 16), (40, 12)], ids=lambda s: f"{s[0]}x{s[1]}")
async def test_ac232_a_smaller_window_has_plain_lines(
    updater: Updater, size: tuple[int, int]
) -> None:
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, f"{OLD} → {NEW}", "33 MB to load", "Update now", "Later")
        assert "│" not in screen_text(made)  # no frame: it needs the room
        await _press(pilot, "enter")
        updater.say(listing(1), loading(21))
        await _shows(pilot, "21 of 33 MB", "60%", "Work on", "Stop")
        updater.say(together(), ready())
        await _shows(pilot, f"onex {NEW} is ready.", "Restart now", "Later")


# W2, W3: nothing before the word


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_ac232_the_package_index_can_be_left_alone(
    updater: Updater, key: str
) -> None:
    updater.answers.clear()
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Looking for a new version…")
        await pilot.press(key)
        assert await until(pilot, lambda: not _open(made))
        assert made.return_value is None
        updater.answers.set()  # it answers too late, and asks nothing any more
        await pilot.pause(0.3)
        assert not _open(made)
        await _update(pilot)
        await _shows(pilot, "Update now")
        assert updater.applied == 0


@pytest.mark.parametrize("keys", [("escape",), ("right", "enter"), ("ctrl+c",)])
async def test_ac232_nothing_is_loaded_before_update_now(
    updater: Updater, keys: tuple[str, ...]
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Update now")
        await _press(pilot, *keys)
        assert await until(pilot, lambda: not _open(made))
        await pilot.pause(0.2)
        assert updater.applied == 0
        assert made.is_running
        assert "Updating" not in screen_text(made)


# W4, W5: what is claimed


async def test_ac231_where_uv_loads_the_files_no_numbers_are_claimed(
    updater: Updater,
) -> None:
    updater.exact, updater.news = False, ()
    updater.released = None
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, f"onex {OLD} → {NEW}", "Update now")
        said = _box(made)
        for claim in ("MB", "about", "What is new", "released"):
            assert claim not in said, said
        await _press(pilot, "enter")
        updater.say(
            by_uv(5, "Reading the package list", 2),
            by_uv(31, "Downloading, 4 of 31 large files", 131),
        )
        await _shows(
            pilot,
            "✓ Read the package list",
            "● Load",
            "Downloading, 4 of 31 large files",
            "2:11",
            "31%",
        )
        said = _box(made)
        for claim in ("MB", "left", "exact"):
            assert claim not in said, said


async def test_ac231_a_time_is_told_only_when_the_speed_is_known(
    updater: Updater,
) -> None:
    updater.takes = None
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "33 MB to load", "Update now")
        assert "on your connection" not in _box(made)
        await _press(pilot, "enter")
        updater.say(loading(1, speed=None, left=None))
        await _shows(pilot, "1 of 33 MB")
        said = _box(made)
        assert "MB/s" not in said, said
        assert "left" not in said, said


async def test_ac231_the_bar_never_goes_back_and_a_load_that_stands_is_said(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        assert "60%" in _box(made)
        # A file that arrived damaged is loaded again: fewer bytes are there.
        updater.say(loading(12, seconds=9, speed=0.0, left=None))
        await _shows(pilot, "12 of 33 MB", "60%")
        await _shows(pilot, "Nothing arrives right now")
        assert "100%" not in _box(made)
        assert "/s" not in _box(made)  # no speed is claimed either


async def test_ac231_the_time_that_it_took_stands_still(updater: Updater) -> None:
    """W21."""
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        updater.say(together(60), ready(72))
        await _shows(pilot, f"onex {NEW} is ready.", "took 1:12")
        await pilot.pause(1.2)
        assert "took 1:12" in _box(made), _box(made)


@pytest.mark.parametrize(
    ("days", "words"),
    [(0, "released today"), (1, "released yesterday"), (9, "released ")],
)
async def test_ac232_the_day_of_the_release_is_said(
    updater: Updater, days: int, words: str
) -> None:
    when = datetime.now(UTC) - timedelta(days=days)
    updater.released = when
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        if days > 1:
            words += when.astimezone().strftime("%b %d").replace(" 0", " ")
        await _shows(pilot, words)


# W6: Work on


async def test_ac232_work_on_hides_the_window_to_one_line_that_follows(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "w")
        assert await until(pilot, lambda: not _open(made))
        assert await until(pilot, lambda: bool(_line(made, f"Updating to onex {NEW}")))
        line = _line(made, f"Updating to onex {NEW}")
        for words in ("60%", "9 seconds left", "/update shows it"):
            assert words in line, line

        updater.say(loading(30, left=7.0))
        assert await until(pilot, lambda: "85%" in _line(made, "Updating to onex"))
        await pilot.press("escape")  # it is for a menu or a task, not for this
        await pilot.press(*"fix it")
        await pilot.pause(0.2)
        assert not updater.was_stopped.is_set()
        assert made.query_one("#prompt", Input).value == "fix it"

        updater.say(together(), ready())
        assert await until(pilot, lambda: bool(_line(made, f"onex {NEW} is ready")))
        assert "/update restarts onex" in _line(made, f"onex {NEW} is ready")
        assert not _open(made)  # nothing jumps in front of who is typing
        assert made.query_one("#prompt", Input).value == "fix it"


async def test_ac232_a_second_update_shows_the_running_one_again(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "enter")  # Work on is the first button
        assert await until(pilot, lambda: not _open(made))
        updater.say(loading(25))
        await _update(pilot)
        await _shows(pilot, "25 of 33 MB", "Stop")
        assert (len(updater.plans), updater.applied) == (1, 1)
        assert not updater.was_stopped.is_set()


async def test_ac232_the_line_takes_the_colours_of_a_new_theme(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "w")
        assert await until(pilot, lambda: bool(_line(made, "Updating to onex")))

        def colours() -> set[str]:
            strips = made.screen._compositor.render_strips()
            row = next(s for s in strips if "Updating to onex" in s.text)
            return {str(x.style.color) for x in row if x.style and x.text.strip()}

        dark = colours()
        made.theme = "onex-light"
        assert await until(pilot, lambda: not colours() & dark), colours()


# W7: the prompt


async def test_ac232_a_typed_task_stays_and_no_key_of_the_window_lands_in_it(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        prompt = made.query_one("#prompt", Input)
        await pilot.press(*"fix the tests")
        await pilot.press("ctrl+p")
        assert await until(pilot, lambda: prompt.value == "/")
        await pilot.press(*"update", "enter")
        assert await until(pilot, lambda: _open(made))
        await _shows(pilot, "Update now")
        await _press(pilot, "x", "right", "left", "space", "backspace", "q")
        await _shows(pilot, "Later")
        await _press(pilot, "escape")
        assert await until(pilot, lambda: not _open(made))
        assert prompt.value == "fix the tests"
        await pilot.press("!")
        assert prompt.value == "fix the tests!"


async def test_ac232_typed_words_stay_through_a_whole_update(updater: Updater) -> None:
    """W7: "Work on", stop, "Try again" and "Later", each with the words in the prompt."""
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        prompt = made.query_one("#prompt", Input)

        async def update() -> None:
            await pilot.press("ctrl+p")
            assert await until(pilot, lambda: prompt.value == "/")
            await pilot.press(*"update", "enter")
            assert await until(pilot, lambda: _open(made))

        await pilot.press(*"fix the tests")
        await update()
        await _shows(pilot, "Update now")
        await _press(pilot, "enter")
        updater.say(listing(1), loading(21))
        await _shows(pilot, "21 of 33 MB")
        await _press(pilot, "x", "w")
        assert await until(pilot, lambda: not _open(made))
        assert prompt.value == "fix the tests"
        await update()
        await _shows(pilot, "21 of 33 MB")
        await _press(pilot, "x", "escape")
        await _shows(pilot, "Try again")
        await _press(pilot, "x", "enter")
        updater.say(loading(21, seconds=0), together(), ready())
        await _shows(pilot, f"onex {NEW} is ready.")
        await _press(pilot, "x", "escape")
        assert await until(pilot, lambda: not _open(made))
        assert prompt.value == "fix the tests"


@pytest.mark.parametrize("name", ["config", "settings", "privacy"])
async def test_ac232_typed_words_stay_when_another_page_is_opened(name: str) -> None:
    """W7: a page that ctrl+p opens takes the words no more than /update does."""
    made = app()
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        prompt = made.query_one("#prompt", Input)
        await pilot.press(*"fix the tests")
        await pilot.press("ctrl+p")
        assert await until(pilot, lambda: prompt.value == "/")
        await pilot.press(*name, "enter")
        assert await until(pilot, lambda: made.screen is not made.screen_stack[0])
        await pilot.press("escape")
        assert await until(pilot, lambda: made.screen is made.screen_stack[0])
        assert prompt.value == "fix the tests"
        await pilot.press("!")
        assert prompt.value == "fix the tests!"


# W8, W13: stopping, and what goes wrong


@pytest.mark.parametrize("size", SIZES, ids=lambda s: f"{s[0]}x{s[1]}")
async def test_ac232_stop_ends_the_update_and_try_again_goes_on(
    updater: Updater, size: tuple[int, int]
) -> None:
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "right", "enter")
        assert await until(pilot, updater.was_stopped.is_set)
        await _shows(
            pilot,
            f"The update was stopped. onex {OLD} is still installed.",
            "The 21 MB that are here already are kept for the next try.",
            "Try again",
            "Close",
        )
        assert made.is_running
        await _press(pilot, "enter")
        updater.say(loading(21, seconds=0))
        await _shows(pilot, "21 of 33 MB")
        assert updater.applied == 2
        updater.say(together(), ready())
        await _shows(pilot, f"onex {NEW} is ready.")


async def test_ac232_enter_tries_again_when_the_update_ends_while_the_window_draws(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W22: the update has a thread of its own, and ends at any moment."""
    made = app()
    fits = tui_update.fitting

    def fitting(
        lines: Sequence[tui_update.Line], rows: int, width: int, console: Console
    ) -> Text:
        end = time.monotonic() + 20
        while made._update and made._update.stopping and time.monotonic() < end:
            time.sleep(0.01)
        return fits(lines, rows, width, console)

    monkeypatch.setattr(tui_update, "fitting", fitting)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "right", "enter")
        await _shows(pilot, "Try again", "Close")
        await _press(pilot, "enter")
        updater.say(loading(21, seconds=0))
        await _shows(pilot, "21 of 33 MB")
        assert updater.applied == 2


async def test_ac232_what_goes_wrong_is_said_and_try_again_goes_on(
    updater: Updater,
) -> None:
    why = f"The disk became full, and nothing was changed. {WORKS}"
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        updater.say(ModelOnexError(why))
        await _shows(pilot, "The disk became full", WORKS, "Try again", "Close")
        assert "Restart" not in _box(made)
        await _press(pilot, "enter")
        updater.say(loading(22))
        await _shows(pilot, "22 of 33 MB")


def test_ac232_every_sentence_of_what_goes_wrong_says_that_onex_still_works() -> None:
    """W13: read from the update itself, so a sentence that is added later counts too. Left out
    is what does not end an update that has begun: an onex that another program has to update,
    and a word after --to that is no version. And the one case in which no onex works."""
    others = {"another_way", "a_copy", "not_a_release", "not_complete"}
    source = Path(handler_onex_update.__file__).read_text(encoding="utf-8")
    named = {
        str(part.value)
        for call in ast.walk(ast.parse(source))
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", "") == "OnexUpdateRefusedError"
        for part in ast.walk(call.args[0])
        if isinstance(part, ast.Constant) and str(part.value).startswith("update_")
    } - {f"update_{name}" for name in others}
    said = {
        name: str(sentence)
        for name, sentence in tui_design().words.items()
        if name in named or name.startswith("update_load_")
    }
    assert len(said) > 20
    works = re.compile(r"onex \{now\} (still works|stays|is still installed)")
    assert not [name for name, sentence in said.items() if not works.search(sentence)]


async def test_ac232_a_hidden_update_that_fails_says_so_in_its_line(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "w")
        assert await until(pilot, lambda: not _open(made))
        updater.say(ModelOnexError(f"The disk became full. {WORKS}"))
        assert await until(pilot, lambda: bool(_line(made, "The update did not work")))
        assert "/update says why" in _line(made, "The update did not work")
        await _update(pilot)
        await _shows(pilot, "The disk became full.", WORKS, "Try again")
        await _press(pilot, "escape")
        assert await until(pilot, lambda: not _open(made))
        assert not _line(made, "The update did not work")  # it was read


async def test_ac232_an_error_nobody_foresaw_does_not_leave_the_window_waiting(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        updater.say(RuntimeError("boom in line 7"))
        await _shows(pilot, f"onex {OLD} is still installed.", "Try again", "Close")
        assert "boom" not in screen_text(made)  # that is for the log


async def test_ac232_an_index_that_does_not_answer_can_be_asked_again(
    updater: Updater,
) -> None:
    updater.refused = [ModelOnexError("Could not read the latest onex version.")]
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Could not read the latest onex version.", "Try again")
        await _press(pilot, "enter")
        await _shows(pilot, "Update now")
        assert len(updater.plans) == 2


# W9


async def test_ac232_an_enter_for_the_state_before_answers_nothing(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        updater.say(together(), ready())
        assert await until(pilot, lambda: "Restart now" in _box(made))
        await pilot.press("enter")  # it was on its way when the question came
        await pilot.pause(0.2)
        assert _open(made)
        assert made.is_running
        assert made.return_value is None
        await _press(pilot, "enter")
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)


# W10, W11, W12, W16: the switch


def test_ac233_the_new_onex_takes_its_place_after_the_tui_has_closed(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    while_open: list[int] = []

    async def use(pilot: Pilot[int]) -> None:
        await start(pilot)
        await _ready(pilot, updater)
        await _press(pilot, "enter")
        assert await until(pilot, lambda: pilot.app.return_value is not None)
        while_open.append(updater.switched)

    _use(monkeypatch, use)
    assert _onex(monkeypatch, updater) == [("/tools/bin/onex", 1)]
    assert while_open == [0]


def test_ac233_after_later_the_new_onex_is_used_when_onex_is_closed(
    updater: Updater,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def use(pilot: Pilot[int]) -> None:
        await start(pilot)
        made = await _ready(pilot, updater)
        await _press(pilot, "escape")
        assert await until(pilot, lambda: not _open(made))
        assert _line(made, f"onex {NEW} is ready"), screen_text(made)
        assert updater.switched == 0
        await command(pilot, "quit")

    _use(monkeypatch, use)
    assert _onex(monkeypatch, updater) == []  # onex was closed, not restarted
    assert updater.switched == 1
    assert f"onex {NEW} is installed" in capsys.readouterr().out


@pytest.mark.parametrize("way", ["quit", "restart"])
def test_ac233_no_file_is_changed_under_a_task_of_another_window(
    updater: Updater,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    way: str,
) -> None:
    async def use(pilot: Pilot[int]) -> None:
        await start(pilot)
        made = await _ready(pilot, updater)
        if way == "restart":
            await _press(pilot, "enter")
            assert await until(pilot, lambda: made.return_value is not None)
            updater.other_task = True  # it began in the moment before the switch
        else:
            await _press(pilot, "escape")
            updater.other_task = True
            await command(pilot, "quit")

    _use(monkeypatch, use)
    monkeypatch.setattr(cli_tui, "UPDATE_WAITS_FOR_A_TASK", 0.3)
    started = _onex(monkeypatch, updater)
    assert updater.switched == 0
    assert updater.was_stopped.is_set()  # and no half of it stays
    assert started == ([("/tools/bin/onex", 0)] if way == "restart" else [])
    assert f"onex {OLD} stays" in capsys.readouterr().out


async def test_ac233_the_restart_waits_for_the_running_task(updater: Updater) -> None:
    model = Working()
    made = app(model)
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await pilot.press(*"count the files", "enter")
        assert await until(pilot, made.busy)
        await _ready(pilot, updater)  # it is loaded while the task runs
        await _shows(
            pilot,
            "A task is still running. onex can restart when it is done.",
            "Restart when it is done",
        )
        await _press(pilot, "enter")
        assert await until(pilot, lambda: not _open(made))
        await pilot.pause(0.7)
        assert made.return_value is None
        assert "onex restarts when your task is done" in _line(made, "is ready")

        await command(pilot, "config")  # a page is open when the task ends
        assert not _open(made)
        model.answers.set()
        assert await until(pilot, lambda: not made.busy())
        await pilot.pause(0.9)
        assert made.return_value is None, "it closed an open page"
        await pilot.press("escape")
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)
        assert updater.switched == 0


def _with(monkeypatch: pytest.MonkeyPatch, model: Backend) -> None:
    """``onex`` asks this model."""

    def made(*, check_updates: bool) -> OnexTui:
        assert check_updates, "onex never looks for a new version"
        return app(model)

    monkeypatch.setattr(cli_tui, "OnexTui", made)


async def _asked(pilot: Pilot[int]) -> OnexTui:
    """A task has its answer, and the next one is half typed."""
    made = pilot.app
    assert isinstance(made, OnexTui)
    await start(pilot)
    await pilot.press(*"count the files", "enter")
    assert await until(pilot, lambda: "There are 7." in screen_text(made))
    await pilot.press(*"half typed")
    return made


async def _back(pilot: Pilot[int], page: str = "") -> OnexTui:
    """onex has started again: the page, and behind it the answer and the typed text."""
    made = pilot.app
    assert isinstance(made, OnexTui)
    if page:
        assert await until(pilot, lambda: type(made.screen).__name__ == page)
        await _press(pilot, "escape")
    assert await until(pilot, lambda: "There are 7." in screen_text(made)), screen_text(
        made
    )
    assert await until(
        pilot, lambda: made.query_one("#prompt", Input).value == "half typed"
    )
    return made


async def _note(pilot: Pilot[int], kind: str) -> str:
    """The note that onex shows after it started."""
    assert await until(pilot, lambda: any(map(str.strip, toasts(pilot.app, kind))))
    return " ".join(" ".join(toasts(pilot.app, kind)).split())


@pytest.mark.parametrize("way", ["Restart now", "Switch now"])
def test_ac233_after_the_restart_the_page_the_answer_and_the_typed_text_are_there(
    updater: Updater, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """W19."""
    model = Working()
    model.answers.set()
    _with(monkeypatch, model)
    pages: list[str] = []
    if way == "Switch now":
        updater.here, updater.takes = updater.size, 6.0

    async def before(pilot: Pilot[int]) -> None:
        made = await _asked(pilot)
        await pilot.press("ctrl+p")
        await pilot.press(*"config", "enter")
        assert await until(pilot, lambda: made.screen is not made.screen_stack[0])
        pages.append(type(made.screen).__name__)
        await pilot.press("ctrl+p")
        assert await until(pilot, lambda: made.query_one("#prompt", Input).has_focus)
        await pilot.press(*"update", "enter")
        assert await until(pilot, lambda: _open(made))
        await _shows(pilot, "Later")
        await _press(pilot, "enter")
        updater.say(listing(1), loading(21), together(), ready())
        if way == "Restart now":
            await _shows(pilot, f"onex {NEW} is ready.")
            await _press(pilot, "enter")
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)

    async def after(pilot: Pilot[int]) -> None:
        assert f"This is onex {NEW}" in (await _note(pilot, "success"))
        (await _back(pilot, pages[0])).exit(0)

    _use(monkeypatch, before)
    assert _onex(monkeypatch, updater) == [("/tools/bin/onex", 1)]
    monkeypatch.setattr(cli_tui, "_version", lambda: NEW)
    _use(monkeypatch, after)
    assert _onex(monkeypatch, updater) == []


def test_ac233_the_answer_that_the_restart_waited_for_is_there(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W19."""
    model = Working()
    _with(monkeypatch, model)

    async def before(pilot: Pilot[int]) -> None:
        made = pilot.app
        assert isinstance(made, OnexTui)
        await start(pilot)
        await pilot.press(*"count the files", "enter")
        assert await until(pilot, made.busy)
        await _ready(pilot, updater)
        await _shows(pilot, "Restart when it is done")
        await _press(pilot, "enter")
        assert await until(pilot, lambda: not _open(made))
        await pilot.press(*"half typed")
        model.answers.set()
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)

    async def after(pilot: Pilot[int]) -> None:
        (await _back(pilot)).exit(0)

    _use(monkeypatch, before)
    assert _onex(monkeypatch, updater) == [("/tools/bin/onex", 1)]
    _use(monkeypatch, after)
    assert _onex(monkeypatch, updater) == []


def test_ac233_an_old_onex_that_starts_again_says_why(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W20."""
    model = Working()
    model.answers.set()
    _with(monkeypatch, model)
    monkeypatch.setattr(cli_tui, "UPDATE_WAITS_FOR_A_TASK", 0.3)

    async def before(pilot: Pilot[int]) -> None:
        made = await _asked(pilot)
        await pilot.press("ctrl+p")
        await pilot.press(*"update", "enter")
        assert await until(pilot, lambda: _open(made))
        await _shows(pilot, "Update now")
        await _press(pilot, "enter")
        updater.say(listing(1), together(), ready())
        await _shows(pilot, f"onex {NEW} is ready.")
        await _press(pilot, "enter")
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)
        updater.other_task = True  # it began in the moment before the switch

    async def after(pilot: Pilot[int]) -> None:
        assert f"onex {OLD} stays" in (await _note(pilot, "warning"))
        assert toasts(pilot.app, "success") == []
        (await _back(pilot)).exit(0)

    _use(monkeypatch, before)
    assert _onex(monkeypatch, updater) == [("/tools/bin/onex", 0)]
    _use(monkeypatch, after)
    assert _onex(monkeypatch, updater) == []


async def test_ac233_later_takes_the_waiting_restart_back(updater: Updater) -> None:
    updater.other_task = True
    made = app()
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await _ready(pilot, updater)
        await _shows(pilot, "Restart when it is done")
        await _press(pilot, "enter")
        assert await until(pilot, lambda: not _open(made))
        await _update(pilot)
        await _shows(pilot, "Restart when it is done")
        await _press(pilot, "escape")
        assert await until(pilot, lambda: not _open(made))
        updater.other_task = False
        await pilot.pause(0.9)
        assert made.return_value is None


def test_ac233_quitting_ends_a_load_and_says_what_is_kept(
    updater: Updater,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def use(pilot: Pilot[int]) -> None:
        await start(pilot)
        made = await _running(pilot, updater)
        await _press(pilot, "w")
        assert await until(pilot, lambda: not _open(made))
        await command(pilot, "quit")

    _use(monkeypatch, use)
    assert _onex(monkeypatch, updater) == []
    assert updater.was_stopped.is_set()
    said = capsys.readouterr().out
    assert "21 MB" in said, said
    assert f"onex {OLD}" in said, said


async def test_ac228_ctrl_c_asks_before_it_ends_a_hidden_load(updater: Updater) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        await _press(pilot, "w")
        assert await until(pilot, lambda: not _open(made))
        await pilot.press("ctrl+c")
        assert await until(pilot, lambda: "Stop it and quit?" in screen_text(made))
        assert "update" in screen_text(made).split("Stop it and quit?")[1]
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert made.return_value is None
        assert not updater.was_stopped.is_set()


async def test_ac228_closing_the_terminal_ends_a_load(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_setup_effect import tui_terminal

    monkeypatch.setattr(tui_terminal, "end_after", lambda _seconds: None)
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _running(pilot, updater)
        made._hung_up()
        assert await until(pilot, updater.was_stopped.is_set)


@pytest.mark.parametrize("gone", ["#u-body", "#u-second", "#u-box"])
async def test_ac232_a_window_that_closes_is_left_alone(
    updater: Updater, gone: str
) -> None:
    """W18: its parts go away one by one, and the look for running tasks comes meanwhile."""
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Update now")
        await made.screen.query_one(gone).remove()
        made._watch_update()
        await _press(pilot, "escape")
        assert await until(pilot, lambda: not _open(made))


# W14


@pytest.mark.parametrize("key", ["enter", "escape"])
async def test_ac237_the_line_for_pip_can_be_copied(
    updater: Updater, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    pip = "pip install --upgrade omninode-onex"
    said = f"This onex still works. It was installed with pip, so pip has to update it: {pip}"
    updater.refused = [OnexUpdateRefusedError(said, command=pip)]
    copied: list[str] = []
    monkeypatch.setattr(
        cli_tui.OnexTui, "copy_to_clipboard", lambda _self, text: copied.append(text)
    )
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, pip, "Copy the line")
        assert _line(made, pip).strip("│ ") == pip  # on a line of its own
        await _press(pilot, key)
        await settle(pilot)
        assert copied == ([pip] if key == "enter" else [])
        assert updater.applied == 0


async def test_ac237_a_copy_of_the_source_has_no_command_to_copy(
    updater: Updater,
) -> None:
    said = say("update_a_copy", folder="/work/onex")
    updater.refused = [OnexUpdateRefusedError(said, command="")]
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Update that copy, and onex is up to date.", "Close")
        for word in ("Copy the line", "Try again"):
            assert word not in _box(made)


# W15


async def test_ac232_opened_from_a_page_that_page_comes_back(updater: Updater) -> None:
    made = app()
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        page = type(made.screen).__name__
        assert page != "Screen"
        await pilot.press("ctrl+p")
        assert await until(pilot, lambda: made.query_one("#prompt", Input).has_focus)
        await pilot.press(*"update", "enter")
        assert await until(pilot, lambda: _open(made))
        await _shows(pilot, "Update now")
        await _press(pilot, "escape")
        assert await until(pilot, lambda: type(made.screen).__name__ == page)


# W17


async def test_ac234_what_is_loaded_already_is_only_switched(updater: Updater) -> None:
    updater.here, updater.takes = updater.size, 6.0
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "✓ Already loaded.", "Switch now", "Later")
        assert "to load" not in _box(made)
        await _press(pilot, "enter")
        updater.say(listing(), together(1), ready(4))
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART)
        assert updater.switched == 0


async def test_ac230_what_is_here_from_the_last_try_is_said(updater: Updater) -> None:
    updater.here = 12 * MB
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(
            pilot, "21 MB to load", "12 MB are here already from the last try."
        )


def test_the_stand_in_is_an_updater() -> None:
    """Positive control: a stand-in that the real updater has left behind proves nothing."""
    import inspect

    from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
        HandlerOnexUpdate,
    )

    for name in (
        "newer",
        "plan",
        "apply",
        "task_runs",
        "load_ahead",
        "remove_leftovers",
    ):
        real = inspect.signature(getattr(HandlerOnexUpdate, name)).parameters
        ours = inspect.signature(getattr(Updater, name)).parameters
        assert list(ours) == list(real), name
    assert Path(cli_tui.__file__).exists()
