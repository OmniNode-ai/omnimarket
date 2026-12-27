# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update in the onex TUI (OMN-25070 AC33, spec amendment 6, 2026-12-08).

Driven headless through the real command tree, with the update handler replaced
by a stand-in so nothing is installed and no index is read.

Failure modes each test catches: /update missing from the / list or out of the
approved order; /update running other code than onex update; updating without
asking, or changing anything after "Not now"; an up-to-date onex or an index
that cannot be read shown as an update; the restart choice missing, or Restart
now not reopening onex; /update while a task runs; the daily notice shown more
than once a day, shown when nothing is newer, slowing or breaking the start when
offline, or checked when the caller did not ask for it.

Added 2026-12-24 (OMN-26620 AC228): what a killed update left is never removed.
Added 2026-12-25: quitting onex waits for a package index that does not answer.
Amended 2026-12-25 (OMN-26620 AC232, AC233): /update opens one window in the centre, which
asks, shows the steps and offers the restart. It also opens while a task runs, and only the
restart waits for that task. The window does not name the step or the time; Esc or Ctrl+C
closes onex, takes only an older note away, or leaves the update running.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.cli.cli_commands import cli
from omnibase_core.errors.model_onex_error import ModelOnexError
from textual.pilot import Pilot

from omnimarket.models.onex_update import EnumOnexUpdateStatus
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_text
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _log_text,
    _Runner,
    _status,
    _type,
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
    ready,
    together,
    updater,
)

__all__ = ["updater"]  # a shared fixture

pytestmark = pytest.mark.unit

NOTICE = f"onex {NEW} is available. Type /update to update."


def _app(*, check_updates: bool = False) -> OnexTui:
    return OnexTui(
        root=cli, runner=_Runner([]), load_status=_status, check_updates=check_updates
    )


async def _settle(
    pilot: Pilot[object], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


async def _update(app: OnexTui, pilot: Pilot[object], *words: str) -> None:
    """/update, until its window says all of this."""
    await _type(pilot, "/update")
    await pilot.press("enter")
    await _window(app, pilot, *words)


async def _window(app: OnexTui, pilot: Pilot[object], *words: str) -> None:
    def said() -> bool:
        opened = isinstance(app.screen, cli_tui.UpdateWindow)
        return opened and all(word in _box(app) for word in words)

    await _settle(pilot, said)
    assert said(), screen_text(app)
    await pilot.pause(0.5)  # as long as it takes to read


def test_tui_update_command_is_the_fifteenth_command() -> None:
    names = [path[0] for path in tui_design().customer_commands]
    # Amended 2026-12-24 (OMN-26620 AC220, AC226): /privacy after /settings, /feedback after /help.
    assert len(names) == 17, names
    assert names[names.index("theme") + 1] == "update", names
    shortcut = tui_design().shortcut_for(["update"])
    assert shortcut is not None
    assert shortcut.action == "update"
    assert shortcut.help == "Update onex; settings and login stay."


async def test_tui_update_command_is_listed(updater: Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await pilot.press("slash")
        listed = [
            next(w for w in str(o.prompt).split() if w.startswith("/"))
            for o in app.query_one("#palette").options
        ]
        assert listed[listed.index("/theme") + 1] == "/update", listed


async def test_tui_update_command_asks_updates_and_offers_restart(
    updater: Updater,
) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _update(app, pilot, f"onex {OLD} → {NEW}", "Update now", "Later")
        assert updater.applied == 0  # nothing before the person says so
        await pilot.click("#u-first")
        updater.say(listing(1), loading(21))
        await _window(app, pilot, "21 of 33 MB", "60%")
        updater.say(together(), ready())
        await _window(app, pilot, f"onex {NEW} is ready.", "Restart now", "Later")
        assert updater.applied == 1
        await pilot.click("#u-second")
        await pilot.pause()
        assert "/update restarts onex" in screen_text(app)
        assert app.return_value is None


async def test_tui_update_command_restart_now_exits_to_reopen(
    updater: Updater,
) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _update(app, pilot, "Update now")
        await pilot.press("enter")
        updater.say(listing(), together(), ready())
        await _window(app, pilot, "Restart now")
        await pilot.press("enter")
        await _settle(pilot, lambda: app.return_value is not None)
    assert app.return_value == cli_tui.RESTART


def test_tui_update_command_restart_reopens_onex(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, list[str]]] = []
    onex = str(tmp_path / "bin" / "onex")
    monkeypatch.setattr(OnexTui, "run", lambda _self: cli_tui.RESTART)
    monkeypatch.setattr(os, "execv", lambda path, argv: calls.append((path, argv)))
    monkeypatch.setattr(sys, "argv", [onex, "tui"])
    assert cli_tui.tui_command.callback is not None
    cli_tui.tui_command.callback()
    assert calls == [(onex, [onex])]


async def test_tui_update_command_not_now_changes_nothing(updater: Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _update(app, pilot, "Later")
        await pilot.click("#u-second")
        await _settle(pilot, lambda: not isinstance(app.screen, cli_tui.UpdateWindow))
        await pilot.pause()
        assert updater.applied == 0
        assert app.is_running


async def test_tui_update_command_already_current(updater: Updater) -> None:
    updater.status = EnumOnexUpdateStatus.CURRENT
    app = _app()
    async with app.run_test() as pilot:
        await _update(app, pilot, f"onex {NEW} is the newest version.")
        assert "Update now" not in screen_text(app)
        assert updater.applied == 0


async def test_tui_update_command_says_why_it_cannot(updater: Updater) -> None:
    why = "Could not read the latest onex version. Nothing was changed."
    updater.refused = [ModelOnexError(why)]
    app = _app()
    async with app.run_test() as pilot:
        await _update(app, pilot, *why.split(". "))
        assert "Update now" not in screen_text(app)
        assert updater.applied == 0


async def test_tui_update_command_notice_once_a_day(
    updater: Updater, tmp_path: Path
) -> None:
    app = _app(check_updates=True)
    async with app.run_test() as pilot:
        await _settle(pilot, lambda: NOTICE in _log_text(app))
        assert NOTICE in _log_text(app)
    assert (updater.looks, updater.plans) == (1, [])

    again = _app(check_updates=True)
    async with again.run_test() as pilot:
        await pilot.pause(0.5)
        assert NOTICE not in _log_text(again)
    assert updater.looks == 1  # read once today

    record = tmp_path / ".onex" / "update_check.json"
    data = json.loads(record.read_text())
    data["checked_at"] = time.time() - 25 * 3600
    record.write_text(json.dumps(data))
    later = _app(check_updates=True)
    async with later.run_test() as pilot:
        await _settle(pilot, lambda: NOTICE in _log_text(later))
        assert NOTICE in _log_text(later)
    assert updater.looks == 2


@pytest.mark.parametrize("case", ["current", "offline"])
async def test_tui_update_command_notice_stays_silent(
    updater: Updater, case: str
) -> None:
    if case == "current":
        updater.status = EnumOnexUpdateStatus.CURRENT
    else:
        updater.refused = [ModelOnexError("Could not read the latest onex version.")]
    app = _app(check_updates=True)
    async with app.run_test() as pilot:
        await _settle(pilot, lambda: updater.looks == 1)
        await pilot.pause(0.3)
        text = _log_text(app)
        assert "is available" not in text
        assert "Could not read" not in text
    assert updater.looks == 1


async def test_tui_update_command_notice_only_when_asked(updater: Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await pilot.pause(0.5)
    assert (updater.looks, updater.plans) == (0, [])


@pytest.mark.parametrize(
    "status", [EnumOnexUpdateStatus.CURRENT, EnumOnexUpdateStatus.AHEAD]
)
async def test_ac228_an_update_with_nothing_newer_clears_what_a_killed_one_left(
    updater: Updater, status: EnumOnexUpdateStatus
) -> None:
    updater.status = status
    app = _app()
    async with app.run_test(size=(80, 24)) as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(pilot, lambda: updater.cleared > 0)
        assert updater.cleared == 1


async def test_ac228_the_tui_names_the_step_and_the_time(updater: Updater) -> None:
    app = _app()
    async with app.run_test(size=(80, 24)) as pilot:
        await _update(app, pilot, "Update now")
        await pilot.press("enter")
        updater.say(listing(1), loading(21))
        read = "✓ Read the exact list of parts 0:05"
        await _window(app, pilot, read, "● Load 21 of 33 MB", "60%", "9 seconds left")
        updater.say(together(9))
        await _window(app, pilot, read, "✓ Load 0:03", "● Put together and check")


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_ac228_esc_and_ctrl_c_stop_the_update_and_onex_stays(
    updater: Updater, key: str
) -> None:
    app = _app()
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _update(app, pilot, "Update now")
        await pilot.press("enter")
        updater.say(listing(1), loading(21))
        await _window(app, pilot, "21 of 33 MB")
        app.toast("That did not work.", "error")  # an older note is on the screen
        await pilot.press(key)
        await _settle(pilot, updater.was_stopped.is_set)
        assert updater.was_stopped.is_set()
        stays = f"The update was stopped. onex {OLD} is still installed."
        await _window(app, pilot, stays, "Try again", "Close")
        assert app.is_running
        assert updater.switched == 0


@pytest.mark.parametrize("asked_by", ["the daily look", "/update"])
def test_ac228_quitting_does_not_wait_for_a_silent_package_index(
    updater: Updater, asked_by: str
) -> None:
    updater.answers.clear()

    async def use() -> None:
        app = _app(check_updates=asked_by == "the daily look")
        async with app.run_test(size=(80, 24)) as pilot:
            if asked_by == "/update":
                await _type(pilot, "/update")
                await pilot.press("enter")
            await _settle(pilot, lambda: bool(updater.plans or updater.looks))

    asyncio.run(use())  # as onex runs: it ends when nothing holds it up any more
    waited = updater.waited
    updater.answers.set()
    assert updater.plans or updater.looks
    assert not waited, "onex waited for the package index"
