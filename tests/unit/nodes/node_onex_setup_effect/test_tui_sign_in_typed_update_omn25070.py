# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typing /update on the sign-in screen with the keyboard (OMN-25070 0.0.4, B1).

Failure modes caught: the keys typed on the sign-in screen went nowhere and Enter
chose "sign in", so /update never ran; another slash command typed there ran
signed out (spec stop 14); quit typed there did not leave.

Added 2026-12-24 (OMN-26620 AC228), listed before the code: an update that runs behind this
screen shows nothing here, neither its steps nor how it ended; Esc does not stop it; its
lines cover the link of a sign-in, or one Esc ends the sign-in and the update together.
Added 2026-12-25: that a download takes long is said only on the screen behind this one, or
here with its end below the window; a second /update looks as if it did nothing, or its
answer and that note take each other's place; the next step wipes away why a sign-in failed;
that the package list is read is not said here; the keys of this screen stay away after that
note; in a low window the logo keeps its lines and pushes the last words out, or is cut; a
line is left out in a window that has room for it, or one of the two under the logo alone; a
choice is broken over two rows, or the choices get a scroll bar.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.models.onex_update import EnumOnexUpdateStatus, ModelOnexUpdateStep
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
from tests.unit.nodes.node_onex_setup_effect.test_tui_update_command_omn25070 import (
    NEW,
    OLD,
    _Updater,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    held = _Disk()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    return held


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Updater:
    fake = _Updater()
    monkeypatch.setattr(cli_tui, "_updater", lambda: fake)
    monkeypatch.setenv("HOME", str(tmp_path))
    return fake


async def _settle(
    pilot: Pilot[int], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


def _keys(text: str) -> list[str]:
    return ["slash" if c == "/" else "space" if c == " " else c for c in text]


async def test_b1_typing_update_and_enter_opens_the_update_flow(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        assert isinstance(app.screen, cli_tui.UpdateScreen)
        assert len(updater.plans) == 1
        assert onex.calls == []  # no sign-in was started


@pytest.mark.parametrize("typed", ["/settings", "/doctor", "/help", "/model", "hello"])
async def test_b1_another_command_typed_on_sign_in_does_not_run(
    disk: _Disk, updater: _Updater, typed: str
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


async def test_b1_quit_typed_on_sign_in_leaves(disk: _Disk, updater: _Updater) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/quit"), "enter")
        await pilot.pause(0.4)
        assert app._exit


async def test_b1_enter_with_nothing_typed_still_signs_in(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await choose(pilot, app, "sign-in")
        await pilot.pause(0.4)
        assert [c[0] for c in onex.calls][:1] == ["login"]


def _step(percent: int, seconds: int, note: str = "") -> ModelOnexUpdateStep:
    doing = "Downloading, 4 of 31 large files"
    return ModelOnexUpdateStep(percent=percent, doing=doing, seconds=seconds, note=note)


def _why_so_long() -> str:
    why = cli_tui._say("update_slow_download")
    return f"{why}\n{cli_tui._say('update_keeps_working', now=OLD)}"


async def _update_here(pilot: Pilot[int], app: OnexTui, updater: _Updater) -> None:
    """/update typed on this screen, in the middle of its download."""
    updater.held = [_step(31, 131)]
    await pilot.pause(0.3)
    await pilot.press(*_keys("/update"), "enter")
    await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
    await pilot.press("y")
    await _settle(pilot, lambda: updater.applied == 1)
    await _settle(pilot, lambda: isinstance(app.screen, SignInScreen))
    await pilot.pause(0.1)


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_ac228_an_update_on_the_first_screen_is_seen_and_can_be_stopped(
    disk: _Disk, updater: _Updater, key: str
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        assert "31%" in _said(app)
        assert "Downloading, 4 of 31 large files, 2:11 · esc cancel" in _said(app)
        await pilot.press(key)
        await _settle(pilot, lambda: "was stopped" in _said(app))
        assert updater.stopped.is_set(), "the update runs on"
        assert _said(app) == f"The update was stopped. onex {OLD} is there."
        assert isinstance(app.screen, SignInScreen)


@pytest.mark.parametrize("found", ["nothing newer", "no connection"])
async def test_ac228_the_first_screen_says_what_update_found(
    disk: _Disk, updater: _Updater, found: str
) -> None:
    said = f"Version {NEW} already installed"
    updater.status = EnumOnexUpdateStatus.CURRENT
    if found == "no connection":
        said = updater.plan_error = "Could not read the latest onex version."
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: said in _said(app))
        assert _said(app) == said


async def test_ac228_a_sign_in_keeps_its_link_while_an_update_runs(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        await asyncio.to_thread(updater.progress, _step(39, 135, _why_so_long()))
        await _settle(pilot, lambda: _said(app).endswith(_why_so_long()))
        await choose(pilot, app, "sign-in")
        await _settle(pilot, lambda: LINK in _said(app))
        await asyncio.to_thread(updater.progress, _step(40, 140))
        await pilot.pause(0.1)
        assert LINK in _said(app)
        await pilot.press("escape")
        await _settle(pilot, lambda: LINK not in _said(app))
        assert not updater.stopped.is_set(), "one Esc ended both"
        await pilot.pause(0.1)
        assert cli_tui._say("gate_keys") in screen_text(app), "the keys stay away"
        await asyncio.to_thread(updater.progress, _step(41, 150))
        await _settle(pilot, lambda: "41%" in _said(app))
        assert "41%" in _said(app)
        await pilot.press("escape")
        await _settle(pilot, updater.stopped.is_set)
        assert updater.stopped.is_set()


async def test_ac228_the_first_screen_says_why_an_update_takes_long(
    disk: _Disk, updater: _Updater
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        note = _why_so_long()
        for step in (_step(31, 132, note), _step(33, 133)):  # it is told only once
            await asyncio.to_thread(updater.progress, step)
        await _settle(pilot, lambda: "33%" in _said(app))
        assert "33%" in _said(app)
        assert _said(app).endswith(f"2:13 · esc cancel\n{note}")
        await pilot.pause(0.1)
        window = " ".join(screen_text(app).split())
        assert f"2:13 · esc cancel {' '.join(note.split())}" in window, window
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _said(app))
        assert _said(app) == f"The update was stopped. onex {OLD} is there."
        await pilot.pause(0.1)
        assert cli_tui._say("gate_keys") in screen_text(app)


_ANSWER = "an update is still running: esc or ctrl+c stops it"


def _all_seen(app: OnexTui) -> None:
    """All that is said stands in the window, and the logo stands there whole or not at all."""
    window = screen_text(app)
    words = " ".join(window.split())
    for line in _said(app).splitlines():
        if "%" not in line:  # the bar itself
            assert " ".join(line.split()) in words, window
    logo = [row for row in window.splitlines() if tui_design().welcome.pixel in row]
    assert len(logo) in (0, 5), window


@pytest.mark.parametrize("asked", ["before the note", "after the note"])
async def test_ac228_a_second_update_on_the_first_screen_is_answered(
    disk: _Disk, updater: _Updater, asked: str
) -> None:
    app = _app(_Onex(disk))
    note = _why_so_long()

    async def tell(step: ModelOnexUpdateStep) -> None:
        await asyncio.to_thread(updater.progress, step)
        await _settle(pilot, lambda: f"{step.percent}%" in _said(app))

    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        if asked == "after the note":
            await tell(_step(35, 192, note))
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: _ANSWER in _said(app))
        if asked == "before the note":
            assert _said(app).endswith(f"2:11 · esc cancel\n{_ANSWER}")
            await tell(_step(33, 133))
            assert _said(app).endswith(f"2:13 · esc cancel\n{_ANSWER}")
            await tell(_step(35, 192, note))
        assert _said(app).endswith(f"3:12 · esc cancel\n{_ANSWER}\n{note}")
        for _ in range(2):  # asked again, nothing stands there twice
            await pilot.press(*_keys("/update"), "enter")
            await pilot.pause(0.1)
        await tell(_step(37, 193))
        assert _said(app).endswith(f"3:13 · esc cancel\n{_ANSWER}\n{note}")
        await pilot.pause(0.1)
        _all_seen(app)
        assert len(updater.plans) == 1
        assert not updater.stopped.is_set()
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _said(app))
        assert _said(app) == f"The update was stopped. onex {OLD} is there."


@pytest.mark.parametrize("window", [(60, 22), (60, 24), (80, 22), (80, 24), (100, 30)])
async def test_ac228_all_that_the_first_screen_says_fits_the_window(
    disk: _Disk, updater: _Updater, window: tuple[int, int]
) -> None:
    app = _app(_Onex(disk, code=1))
    way = cli_tui._say("gate_sign_in")
    failed = [cli_tui._say(w, choice=way) for w in ("gate_failed", "gate_failed_again")]
    async with app.run_test(size=window) as pilot:
        await _update_here(pilot, app, updater)
        _all_seen(app)
        await asyncio.to_thread(updater.progress, _step(35, 192, _why_so_long()))
        await _settle(pilot, lambda: "35%" in _said(app))
        await pilot.pause(0.1)
        _all_seen(app)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: _ANSWER in _said(app))
        await pilot.pause(0.1)
        _all_seen(app)
        for at, why in enumerate(failed):
            await choose(pilot, app, "sign-in")
            await _settle(pilot, lambda why=why: why in _said(app))
            await asyncio.to_thread(updater.progress, _step(40 + at, 200))
            await _settle(pilot, lambda at=at: f"{40 + at}%" in _said(app))
            below = f"\n{why}\n{_ANSWER}\n{_why_so_long()}"
            assert _said(app).endswith(below), _said(app)
            await pilot.pause(0.1)
            _all_seen(app)
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _said(app))
        await pilot.pause(0.1)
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
    disk: _Disk, updater: _Updater, width: int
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
        await asyncio.to_thread(updater.progress, _step(35, 192, _why_so_long()))
        await _settle(pilot, lambda: "35%" in _said(app))
        await in_every_height()
        await choose(pilot, app, "sign-in")
        failed = cli_tui._say("gate_failed", choice=cli_tui._say("gate_sign_in"))
        await _settle(pilot, lambda: failed in _said(app))
        await asyncio.to_thread(updater.progress, _step(37, 193))
        await _settle(pilot, lambda: "37%" in _said(app))
        await in_every_height()
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _said(app))
        assert _said(app).endswith(failed)
        await in_every_height()
        onex.hang = True
        await choose(pilot, app, "sign-in")
        await _settle(pilot, lambda: LINK in _said(app))
        assert LINK in _said(app)
        await in_every_height()


async def test_ac228_why_a_sign_in_failed_stays_while_an_update_runs(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk, code=1)
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await _update_here(pilot, app, updater)
        await choose(pilot, app, "sign-in")
        way = cli_tui._say("gate_sign_in")
        failed = cli_tui._say("gate_failed", choice=way)
        await _settle(pilot, lambda: failed in _said(app))
        for step in (_step(33, 133), _step(35, 192, _why_so_long()), _step(37, 193)):
            await asyncio.to_thread(updater.progress, step)
        await _settle(pilot, lambda: "37%" in _said(app))
        assert _said(app).endswith(f"3:13 · esc cancel\n{failed}\n{_why_so_long()}"), (
            _said(app)
        )
        await pilot.pause(0.1)
        window = " ".join(screen_text(app).split())
        assert f"{failed} {' '.join(_why_so_long().split())}" in window, window
        await pilot.press("escape")
        await _settle(pilot, lambda: "was stopped" in _said(app))
        stopped = f"The update was stopped. onex {OLD} is there."
        assert _said(app) == f"{stopped}\n{failed}"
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
    disk: _Disk, updater: _Updater, key: str
) -> None:
    updater.answers.clear()
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: bool(_said(app)))
        assert _said(app) == "Reading the package list · esc cancel"
        await pilot.press(key)
        await _settle(pilot, lambda: "changed" in _said(app))
        assert _said(app) == "Nothing was changed."
        assert isinstance(app.screen, SignInScreen)
        updater.answers.set()
