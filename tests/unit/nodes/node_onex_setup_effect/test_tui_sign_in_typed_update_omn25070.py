# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typing /update on the sign-in screen with the keyboard (OMN-25070 0.0.4, B1).

Failure modes caught: the keys typed on the sign-in screen went nowhere and Enter
chose "sign in", so /update never ran; another slash command typed there ran
signed out (spec stop 14); quit typed there did not leave.

Added 2026-12-24 (OMN-26620 AC228), listed before the code: an update that runs behind this
screen shows nothing here, neither its steps nor how it ended; Esc does not stop it; its
lines cover the link of a sign-in, or one Esc ends the sign-in and the update together.
Added 2026-12-25: a second /update looks as if it did nothing; the next step wipes away why a
sign-in failed; that the package list is read is not said here; the keys of this screen stay
away after an update; in a low window the logo keeps its lines and pushes the last words out,
or is cut; a line is left out in a window that has room for it, or one of the two under the
logo alone; a choice is broken over two rows, or the choices get a scroll bar.
Amended 2026-12-25 (OMN-26620 AC232): an update has its own window over this screen. While
that is closed, one line here follows the update, below all that a sign-in says.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import pytest
from omnibase_core.errors.model_onex_error import ModelOnexError
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Static

from omnimarket.models.onex_update import EnumOnexUpdateStatus
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SignInScreen
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose, screen_text
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    LINK,
    _app,
    _Disk,
    _Onex,
    _said,
)
from tests.unit.nodes.node_onex_setup_effect.test_update_window_omn26620_a34 import (
    _box,
)
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    NEW,
    OLD,
    Updater,
    listing,
    loading,
    updater,
)

__all__ = ["updater"]  # a shared fixture

pytestmark = pytest.mark.unit


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    held = _Disk()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    return held


async def _settle(
    pilot: Pilot[int], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


def _keys(text: str) -> list[str]:
    return ["slash" if c == "/" else "space" if c == " " else c for c in text]


async def test_b1_typing_update_and_enter_opens_the_update_flow(
    disk: _Disk, updater: Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: "Update now" in screen_text(app))
        assert isinstance(app.screen, cli_tui.UpdateWindow)
        assert len(updater.plans) == 1
        assert onex.calls == []  # no sign-in was started


@pytest.mark.parametrize("typed", ["/settings", "/doctor", "/help", "/model", "hello"])
async def test_b1_another_command_typed_on_sign_in_does_not_run(
    disk: _Disk, updater: Updater, typed: str
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys(typed), "enter")
        await pilot.pause(0.4)
        assert isinstance(app.screen, SignInScreen)
        assert updater.plans == []
        assert [c for c in onex.calls if c[0] != "login"] == []


async def test_b1_quit_typed_on_sign_in_leaves(disk: _Disk, updater: Updater) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/quit"), "enter")
        await pilot.pause(0.4)
        assert app._exit


async def test_b1_enter_with_nothing_typed_still_signs_in(
    disk: _Disk, updater: Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await choose(pilot, app, "sign-in")
        await pilot.pause(0.4)
        assert [c[0] for c in onex.calls][:1] == ["login"]


def _line(app: OnexTui) -> str:
    """The one line of an update whose window is closed."""
    line = app.screen.query_one("#gate-update", Static)
    return str(line.content) if line.display else ""


async def _loads_here(pilot: Pilot[int], app: OnexTui, updater: Updater) -> None:
    """/update typed on this screen, in the middle of its load."""
    await pilot.pause(0.3)
    await pilot.press(*_keys("/update"), "enter")
    await _settle(pilot, lambda: "Update now" in screen_text(app))
    await pilot.pause(0.5)  # as long as it takes to read
    await pilot.press("enter")
    updater.say(listing(1), loading(21))
    await _settle(pilot, lambda: "21 of 33 MB" in screen_text(app))
    assert "21 of 33 MB" in screen_text(app)


async def _update_here(pilot: Pilot[int], app: OnexTui, updater: Updater) -> None:
    """The same, and its window is closed."""
    await _loads_here(pilot, app, updater)
    await pilot.press("w")
    await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
    await _settle(pilot, lambda: "60%" in _line(app))
    assert "60%" in _line(app)
    await pilot.pause(0.1)


async def _stop_it(pilot: Pilot[int], app: OnexTui) -> None:
    """/update again, Esc for the update, and Esc for its window."""
    await pilot.press(*_keys("/update"), "enter")
    await _settle(pilot, lambda: "esc stop" in screen_text(app))
    await pilot.press("escape")
    await _settle(pilot, lambda: "was stopped" in screen_text(app))
    await pilot.press("escape")
    await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
    assert isinstance(app.screen, SignInScreen)
    await pilot.pause(0.1)


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_ac228_an_update_on_the_first_screen_is_seen_and_can_be_stopped(
    disk: _Disk, updater: Updater, key: str
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _loads_here(pilot, app, updater)
        await pilot.press(key)
        await _settle(pilot, lambda: "was stopped" in screen_text(app))
        assert updater.was_stopped.is_set(), "the update runs on"
        assert f"onex {OLD} is still installed." in screen_text(app)
        await pilot.press("escape")
        await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
        assert isinstance(app.screen, SignInScreen)
        assert _line(app) == ""


@pytest.mark.parametrize("found", ["nothing newer", "no connection"])
async def test_ac228_the_first_screen_says_what_update_found(
    disk: _Disk, updater: Updater, found: str
) -> None:
    said = f"onex {NEW} is the newest version."
    updater.status = EnumOnexUpdateStatus.CURRENT
    if found == "no connection":
        said = "Could not read the latest onex version."
        updater.refused = [ModelOnexError(said)]
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: said in screen_text(app))
        assert said in screen_text(app)
        await pilot.press("escape")
        await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
        assert isinstance(app.screen, SignInScreen)


async def test_ac228_a_sign_in_keeps_its_link_while_an_update_runs(
    disk: _Disk, updater: Updater
) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        await choose(pilot, app, "sign-in")
        await _settle(pilot, lambda: LINK in _said(app))
        updater.say(loading(25))
        await _settle(pilot, lambda: "71%" in _line(app))
        assert "71%" in _line(app)
        assert LINK in _said(app)
        await pilot.press("escape")
        await _settle(pilot, lambda: LINK not in _said(app))
        assert LINK not in _said(app)
        assert not updater.was_stopped.is_set(), "one Esc ended both"
        await pilot.pause(0.1)
        assert cli_tui._say("gate_keys") in screen_text(app), "the keys stay away"
        updater.say(loading(30))
        await _settle(pilot, lambda: "85%" in _line(app))
        assert "85%" in _line(app)
        await _stop_it(pilot, app)
        assert updater.was_stopped.is_set()


async def test_ac228_a_second_update_on_the_first_screen_is_answered(
    disk: _Disk, updater: Updater
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: "21 of 33 MB" in screen_text(app))
        assert isinstance(app.screen, cli_tui.UpdateWindow)
        assert "21 of 33 MB" in screen_text(app)
        assert (len(updater.plans), updater.applied) == (1, 1)
        assert not updater.was_stopped.is_set()


async def test_ac228_the_first_screen_says_why_an_update_takes_long(
    disk: _Disk, updater: Updater
) -> None:
    why = "The download takes a while from here."
    stop = f"You can stop at any time: onex {OLD} keeps working until the new one is ready."
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _loads_here(pilot, app, updater)
        updater.say(
            loading(22, seconds=60, speed=0.1, left=110, note=f"{why}\n{stop}"),
            loading(23, seconds=61, speed=0.1, left=100),  # it is told only once
        )
        await _settle(pilot, lambda: "23 of 33 MB" in _box(app))
        window = _box(app)
        assert all(words in window for words in ("23 of 33 MB", why, stop)), window
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _box(app))
        assert f"The update was stopped. onex {OLD} is still installed." in _box(app)
        await pilot.pause(0.5)  # as long as it takes to read
        await pilot.press("escape")
        await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
        await _settle(pilot, lambda: cli_tui._say("gate_keys") in screen_text(app))
        assert cli_tui._say("gate_keys") in screen_text(app)


@pytest.mark.parametrize("gone", ["#gate-update", "#gate-row", "#gate-keys"])
async def test_ac228_a_first_screen_that_closes_is_left_alone(
    disk: _Disk, updater: Updater, gone: str
) -> None:
    """Its parts go away one by one, and the line of the update is drawn meanwhile."""
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        first = app.screen
        assert isinstance(first, SignInScreen)
        await first.query_one(gone).remove()
        app._watch_update()
        first.update_says(Text("onex 0.0.4 is ready"))


def _all_seen(app: OnexTui) -> None:
    """All that is said stands in the window, and the logo stands there whole or not at all."""
    window = screen_text(app)
    words = " ".join(window.split())
    for line in (*_said(app).splitlines(), _line(app)):
        assert " ".join(line.split()) in words, window
    logo = [row for row in window.splitlines() if tui_design().welcome.pixel in row]
    assert len(logo) in (0, 5), window


@pytest.mark.parametrize("window", [(60, 22), (60, 24), (80, 22), (80, 24), (100, 30)])
async def test_ac228_all_that_the_first_screen_says_fits_the_window(
    disk: _Disk, updater: Updater, window: tuple[int, int]
) -> None:
    app = _app(_Onex(disk, code=1))
    way = cli_tui._say("gate_sign_in")
    failed = [cli_tui._say(w, choice=way) for w in ("gate_failed", "gate_failed_again")]
    async with app.run_test(size=window) as pilot:
        await _update_here(pilot, app, updater)
        _all_seen(app)
        updater.say(loading(22, seconds=40, speed=0.1, left=110))
        await _settle(pilot, lambda: "62%" in _line(app))
        await pilot.pause(0.1)
        _all_seen(app)
        for at, why in enumerate(failed):
            await choose(pilot, app, "sign-in")
            await _settle(pilot, lambda why=why: why in _said(app))
            updater.say(loading(25 + 5 * at))
            percent = f"{(71, 85)[at]}%"
            await _settle(pilot, lambda percent=percent: percent in _line(app))
            assert percent in _line(app)
            assert _said(app).endswith(why), _said(app)
            await pilot.pause(0.1)
            _all_seen(app)
        await _stop_it(pilot, app)
        _all_seen(app)
        shown = screen_text(app)
        assert tui_design().welcome.pixel in shown, "the logo stays away"
        assert cli_tui._say("gate_keys") in shown, "the keys stay away"


def _nothing_left_out(app: OnexTui) -> None:
    """What is not in the window has no room there, and free rows go before any words."""
    _all_seen(app)
    window = screen_text(app)
    assert app.screen.max_scroll_y == 0, f"a part is below the edge\n{window}"
    words = " ".join(window.split())
    welcome = tui_design().welcome
    under = {line in words for line in (welcome.headline, welcome.subline)}
    assert len(under) == 1, f"one of the two lines stands alone\n{window}"
    choices = app.screen.query_one("#gate-choices")
    if choices.display:
        ways = [cli_tui._say(f"gate_{way}") for way in ("local", "sign_in", "exit")]
        rows = window.splitlines()
        at = [next(n for n, row in enumerate(rows) if way in row) for way in ways]
        assert at == [at[0], at[0] + 1, at[0] + 2], f"a choice is broken\n{window}"
        assert not choices.show_vertical_scrollbar
    about = cli_tui._say("gate_about")
    missing = {}
    if welcome.pixel not in window:
        missing["the logo"] = 5
    elif under == {False}:
        missing["the lines under the logo"] = 3
    if about not in words:
        missing["what onex does"] = 1 + math.ceil(len(about) / (app.size.width - 4))
    if choices.display and cli_tui._say("gate_keys") not in words:
        missing["the keys"] = 2
    seen = [at for at, row in enumerate(window.splitlines()) if row.strip()]
    free = app.size.height - (seen[-1] - seen[0] + 1)
    assert all(free < need for need in missing.values()), (
        f"{free} rows are free, and there is not {missing}\n{window}"
    )
    brand = welcome.brand.partition(" · ")[0]
    assert not missing or brand not in words, f"there is not {missing}\n{window}"


@pytest.mark.parametrize("width", [60, 70, 80, 100])
async def test_ac228_the_first_screen_leaves_out_only_what_has_no_room(
    disk: _Disk, updater: Updater, width: int
) -> None:
    onex = _Onex(disk, code=1)
    app = _app(onex)
    async with app.run_test(size=(width, 34)) as pilot:

        async def in_every_height() -> None:
            for height in range(22, 35):
                await pilot.resize_terminal(width, height)
                deadline = time.monotonic() + 5
                while True:  # a busy computer draws the new window a moment later
                    await pilot.pause(0.05)
                    try:
                        assert app.screen.size == (width, height)
                        _nothing_left_out(app)
                        break
                    except AssertionError:
                        if time.monotonic() > deadline:
                            raise

        await pilot.pause(0.3)
        await in_every_height()
        await pilot.press(*_keys("/update"), *"a" * 80)  # longer than its box is wide
        await in_every_height()
        await pilot.press("escape")
        await _update_here(pilot, app, updater)
        await in_every_height()
        await choose(pilot, app, "sign-in")
        failed = cli_tui._say("gate_failed", choice=cli_tui._say("gate_sign_in"))
        await _settle(pilot, lambda: failed in _said(app))
        updater.say(loading(22, seconds=40, speed=0.1, left=110))
        await _settle(pilot, lambda: "62%" in _line(app))
        await in_every_height()
        await _stop_it(pilot, app)
        assert _said(app).endswith(failed)
        await in_every_height()
        onex.hang = True
        await choose(pilot, app, "sign-in")
        await _settle(pilot, lambda: LINK in _said(app))
        assert LINK in _said(app)
        await in_every_height()


async def test_ac228_a_moment_too_tall_leaves_no_scroll_bar_behind(
    disk: _Disk, updater: Updater
) -> None:
    """A line that comes while the terminal is resized is laid out once for the size before.
    The scroll bar of that moment took two columns, and with them a line took one more row:
    so the bar stayed."""
    app = _app(_Onex(disk))
    async with app.run_test(size=(70, 34)) as pilot:
        await pilot.pause(0.3)
        screen = app.screen
        assert isinstance(screen, SignInScreen)
        for height in range(22, 35):
            await pilot.resize_terminal(70, height)
            await _settle(pilot, lambda: screen.max_scroll_y == 0)
            tall = screen.query_one("#gate-update", Static)
            tall.display = True
            tall.update("one row\n" * 40)
            await _settle(pilot, lambda: screen.virtual_size.height > 40)
            screen.update_says(Text("one row"))
            await _settle(pilot, lambda: screen.max_scroll_y == 0)
            assert screen.max_scroll_y == 0, f"{height} rows\n{screen_text(app)}"
            screen.update_says(None)


async def test_ac228_why_a_sign_in_failed_stays_while_an_update_runs(
    disk: _Disk, updater: Updater
) -> None:
    onex = _Onex(disk, code=1)
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        await choose(pilot, app, "sign-in")
        way = cli_tui._say("gate_sign_in")
        failed = cli_tui._say("gate_failed", choice=way)
        await _settle(pilot, lambda: failed in _said(app))
        updater.say(loading(25), loading(30))
        await _settle(pilot, lambda: "85%" in _line(app))
        assert "85%" in _line(app)
        assert _said(app) == failed
        await pilot.pause(0.1)
        window = " ".join(screen_text(app).split())
        assert f"{failed} {' '.join(_line(app).split())}" in window, window
        await _stop_it(pilot, app)
        assert (_said(app), _line(app)) == (failed, "")
        onex.hang = True
        await choose(pilot, app, "sign-in")
        await _settle(pilot, lambda: LINK in _said(app))
        assert failed not in _said(app)
        await pilot.press("escape")
        cancelled = cli_tui._say("gate_cancelled", choice=way)
        await _settle(pilot, lambda: _said(app) == cancelled)
        assert _said(app) == cancelled


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_ac228_the_first_screen_says_that_the_package_list_is_read(
    disk: _Disk, updater: Updater, key: str
) -> None:
    updater.answers.clear()
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/update"), "enter")
        said = "Looking for a new version…"
        await _settle(pilot, lambda: said in screen_text(app))
        assert said in screen_text(app)
        await pilot.press(key)
        await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
        assert app.is_running
        updater.answers.set()  # the answer comes too late, and asks nothing
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        assert _line(app) == ""
        assert updater.applied == 0
