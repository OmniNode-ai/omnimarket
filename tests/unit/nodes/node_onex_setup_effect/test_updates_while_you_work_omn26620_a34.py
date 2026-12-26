# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex loads a new version while a person works only once they allowed it (OMN-26620 AC234).

Driven as a person does it, with the stand-in for the updater of the window's own tests. What
the package index is really asked is counted in tests/e2e.

Failure modes, listed before the code:
Q1  A file is loaded before a person allowed it: they gave no answer, they want only to be
    told, or their answer cannot be read.
Q2  With the looks turned off the package index is asked all the same; or /update, which the
    person types, looks no more either.
Q3  A new version is announced as loaded before it is, or not at all when it could not be
    loaded; or what went wrong with a load that nobody asked for just now fills the screen.
Q4  /update loads beside the quiet load, or the quiet load does not go on after "Later".
Q5  The question comes again after it was answered, or where a yes would change nothing; or
    its key lands in the prompt.
Q6  Closing onex waits for the quiet load, or the load does not go on at the next start.
Q7  The choice in the settings is not kept, is shown as kept when it was not, or does not end
    the load that runs.
Q8  At 80x24 the choice in the settings is cut, or pushes another button off the page.
Q9  /privacy does not say which address onex asks, or when.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from omnibase_core.errors.model_onex_error import ModelOnexError
from textual.pilot import Pilot
from textual.widgets import Button, Input

from omnimarket.handlers.update_record import chosen, keep, kept
from omnimarket.models.onex_update import EnumOnexUpdateStatus
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    click_when_shown,
    command,
    offline,
    one,
    screen_text,
    start,
    text_in,
    toasts,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text
from tests.unit.nodes.node_onex_setup_effect.test_update_window_omn26620_a34 import (
    _box,
    _onex,
    _open,
    _press,
    _running,
    _shows,
    _update,
    _use,
    installed,
)
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    NEW,
    OLD,
    Updater,
    updater,
)

__all__ = ["installed", "offline", "updater"]  # shared fixtures

pytestmark = pytest.mark.unit

AVAILABLE = f"onex {NEW} is available. Type /update to update."
LOADED = f"onex {NEW} is loaded. Type /update to switch to it."
ASKS = "Press b to have new versions loaded while you work."
SIZES = ((80, 24), (100, 30), (130, 38))


def _own() -> Path:
    """~/.onex of this test."""
    return Path.home() / ".onex"


def _day(choice: object = None) -> OnexTui:
    """onex on a new day, for a person who chose this about new versions."""
    if choice is not None:
        keep(_own(), updates=choice)
    made = app()
    made._check_updates = True
    return made


async def _says(pilot: Pilot[int], words: str) -> None:
    made = pilot.app
    assert isinstance(made, OnexTui)
    assert await until(pilot, lambda: words in _log_text(made)), _log_text(made)


# Q1 to Q3: what the daily look does with each answer


@pytest.mark.parametrize("choice", [None, "tell", "yes", ["load"], 1])
async def test_ac234_nothing_is_loaded_before_a_person_allowed_it(
    updater: Updater, choice: object
) -> None:
    made = _day(choice)
    async with made.run_test(size=(100, 30)) as pilot:
        await _says(pilot, AVAILABLE)
        await pilot.pause(0.4)
        assert (updater.looks, updater.plans, updater.ahead) == (1, [], [])
        assert LOADED not in _log_text(made)


async def test_ac234_once_allowed_a_new_version_is_loaded_and_then_said(
    updater: Updater,
) -> None:
    updater.ahead_ends.clear()
    made = _day("load")
    async with made.run_test(size=(100, 30)) as pilot:
        assert await until(pilot, lambda: bool(updater.ahead))
        await pilot.pause(0.4)
        assert NEW not in _log_text(made), "it is announced before it is here"
        updater.ahead_ends.set()
        await _says(pilot, LOADED)
        assert AVAILABLE not in _log_text(made)
    assert [plan.target for plan in updater.ahead] == [NEW]
    assert len(updater.plans) == 1


@pytest.mark.parametrize(
    "why",
    [
        ModelOnexError("The package index has trouble right now."),
        OSError("disk on fire"),
        ValueError("nobody foresaw it"),
        "uv chooses the files",
    ],
)
async def test_ac234_a_version_that_could_not_be_loaded_is_still_named(
    updater: Updater, why: Exception | str
) -> None:
    if isinstance(why, Exception):
        updater.ahead_refused.append(why)
    else:
        updater.exact = False
    made = _day("load")
    async with made.run_test(size=(100, 30), notifications=True) as pilot:
        await _says(pilot, AVAILABLE)
        assert str(why) not in _log_text(made)
        assert LOADED not in _log_text(made)
        assert toasts(made, "error") == []
    assert len(updater.ahead) == isinstance(why, Exception)


async def test_ac234_turned_off_the_index_is_asked_only_when_a_person_asks(
    updater: Updater,
) -> None:
    made = _day("off")
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await pilot.pause(0.6)
        assert (updater.looks, updater.plans) == (0, [])
        assert NEW not in _log_text(made)
        await _update(pilot)
        await _shows(pilot, f"onex {OLD} → {NEW}", "Update now")
        assert len(updater.plans) == 1
        assert ASKS not in _box(made), "it was answered: not at all"
        await _press(pilot, "escape")
        await pilot.pause(0.4)
    assert updater.ahead == []


@pytest.mark.parametrize("choice", ["tell", "load"])
async def test_ac234_nothing_is_said_or_loaded_without_a_newer_version(
    updater: Updater, choice: str
) -> None:
    updater.status = EnumOnexUpdateStatus.CURRENT
    made = _day(choice)
    async with made.run_test(size=(100, 30)) as pilot:
        assert await until(pilot, lambda: bool(updater.looks or updater.plans))
        await pilot.pause(0.5)
        assert "/update" not in _log_text(made)
    assert updater.ahead == []


# Q4: the window and the quiet load


async def test_ac234_update_ends_the_quiet_load_and_later_goes_on_with_it(
    updater: Updater,
) -> None:
    updater.ahead_ends.clear()
    made = _day("load")
    async with made.run_test(size=(100, 30)) as pilot:
        assert await until(pilot, lambda: bool(updater.ahead))
        await _update(pilot)
        assert await until(pilot, updater.ahead_stopped.is_set)
        await _shows(pilot, "Update now")
        assert ASKS not in _box(made), "it was answered: yes"
        assert len(updater.ahead) == 1
        await _press(pilot, "escape")
        assert await until(pilot, lambda: len(updater.ahead) == 2)
        updater.ahead_ends.set()
        await _says(pilot, LOADED)
        assert _log_text(made).count(NEW) == 1, _log_text(made)


async def test_ac234_an_update_that_runs_is_the_only_one_that_loads(
    updater: Updater,
) -> None:
    updater.ahead_ends.clear()
    made = _day("load")
    async with made.run_test(size=(100, 30)) as pilot:
        assert await until(pilot, lambda: bool(updater.ahead))
        await _running(pilot, updater)
        assert updater.ahead_stopped.is_set()
        await _press(pilot, "w")
        assert await until(pilot, lambda: not _open(made))
        await _update(pilot)
        await _press(pilot, "escape")  # stop
        await _shows(pilot, "The update was stopped.")
        await _press(pilot, "escape")
        await pilot.pause(0.5)
        assert len(updater.ahead) == 1, "what a person stopped goes on by itself"


# Q5: the question


async def test_ac234_the_window_asks_once_and_a_yes_begins_to_load(
    updater: Updater,
) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, ASKS)
        assert updater.ahead == []
        await _press(pilot, "b")
        await _shows(pilot, "New versions load while you work. /settings turns it off.")
        assert ASKS not in _box(made)
        assert chosen(_own()) == "load"
        await pilot.pause(0.3)
        assert updater.ahead == [], "it loads beside the open window"

        await _press(pilot, "escape")
        await _says(pilot, LOADED)
        assert len(updater.ahead) == 1
        assert made.query_one("#prompt", Input).value == ""

        await _update(pilot)
        await _shows(pilot, "Update now")
        assert ASKS not in _box(made)


async def test_ac234_later_without_an_answer_loads_nothing(updater: Updater) -> None:
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, ASKS)
        await _press(pilot, "escape")
        await pilot.pause(0.5)
        assert updater.ahead == []
        assert chosen(_own()) is None
        await _update(pilot)
        await _shows(pilot, ASKS)


@pytest.mark.parametrize("why", ["uv chooses the files", "all is here"])
async def test_ac234_nothing_is_asked_where_a_yes_would_change_nothing(
    updater: Updater, why: str
) -> None:
    if why == "all is here":
        updater.here = updater.size
    else:
        updater.exact = False
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, "Later")
        assert "Press b" not in _box(made)
        await _press(pilot, "b")
        await pilot.pause(0.2)
        assert chosen(_own()) is None


async def test_ac234_a_yes_that_cannot_be_kept_is_not_said_to_be(
    updater: Updater, tmp_path: Path
) -> None:
    made = app()
    async with made.run_test(size=(100, 30), notifications=True) as pilot:
        await start(pilot)
        await _update(pilot)
        await _shows(pilot, ASKS)
        if (tmp_path / ".onex").exists():
            (tmp_path / ".onex").rename(tmp_path / "moved")
        (tmp_path / ".onex").write_text("not a folder")
        await _press(pilot, "b")
        assert await until(pilot, lambda: bool(toasts(made, "error")))
        await _shows(pilot, ASKS)
        await _press(pilot, "escape")
        await pilot.pause(0.4)
    assert updater.ahead == []


# Q6: closing onex


def test_ac234_closing_onex_ends_the_load_and_the_next_start_goes_on(
    updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep(_own(), updates="load")
    updater.ahead_ends.clear()

    async def close(pilot: Pilot[int]) -> None:
        assert await until(pilot, lambda: bool(updater.ahead))
        pilot.app.exit(0)

    _use(monkeypatch, close)
    began = time.monotonic()
    _onex(monkeypatch, updater)
    assert updater.ahead_stopped.wait(2)
    assert time.monotonic() - began < 10

    async def stay(pilot: Pilot[int]) -> None:
        assert await until(pilot, lambda: len(updater.ahead) == 2), "it does not go on"
        await _says(pilot, LOADED)
        pilot.app.exit(0)

    updater.ahead_ends.set()
    _use(monkeypatch, stay)
    _onex(monkeypatch, updater)
    assert len(updater.plans) == 2

    async def again(pilot: Pilot[int]) -> None:
        await pilot.pause(0.8)
        pilot.app.exit(0)

    _use(monkeypatch, again)
    _onex(monkeypatch, updater)
    assert (len(updater.plans), len(updater.ahead)) == (2, 2), "twice on one day"


# Q7, Q8: the settings


async def _settings(pilot: Pilot[int], state: str, button: str) -> None:
    """The page shows this choice and this button, and every button as a whole.

    Within 0.2 s of a press no button of Textual takes another one: it waits for that too.
    """
    made = pilot.app
    assert isinstance(made, OnexTui)

    def shown() -> bool:
        row = " ".join(text_in(made, one(made, "#supdates")).split())
        switch = one(made, "#settings-updates")
        said = button in text_in(made, switch)
        return row == state and said and not switch.has_class("-active")

    assert await until(pilot, shown), screen_text(made)
    width, height = made.size
    for shown_button in made.screen.query(Button):
        if not shown_button.display or not shown_button.region.area:
            continue
        area = shown_button.region
        panel = next(
            w.region for w in shown_button.ancestors if w.has_class("dp-panel")
        )
        assert panel.contains_region(area), f"{shown_button.id}\n{screen_text(made)}"
        assert area.bottom < height, f"{shown_button.id}\n{screen_text(made)}"
        assert area.right <= width
        assert str(shown_button.label) in text_in(made, shown_button)


@pytest.mark.parametrize("size", SIZES)
async def test_ac234_the_settings_offer_all_three_and_keep_the_choice(
    updater: Updater, size: tuple[int, int]
) -> None:
    updater.status = EnumOnexUpdateStatus.CURRENT
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        for state, button, kept_as in (
            ("Updates Told once a day", "Load them while I work", None),
            ("Updates Load while you work", "Turn updates off", "load"),
            ("Updates Off", "Tell me once a day", "off"),
            ("Updates Told once a day", "Load them while I work", "tell"),
        ):
            await _settings(pilot, state, button)
            assert chosen(_own()) == kept_as
            await click_when_shown(pilot, "#settings-updates")
        assert await until(pilot, lambda: chosen(_own()) == "load")
        said = json.loads((Path.home() / ".onex" / "update_check.json").read_text())
        assert said["updates"] == "load"


async def test_ac234_a_choice_that_cannot_be_kept_is_not_shown_as_kept(
    updater: Updater, tmp_path: Path
) -> None:
    (tmp_path / ".onex").write_text("not a folder")
    made = app()
    async with made.run_test(size=(100, 30), notifications=True) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await _settings(pilot, "Updates Told once a day", "Load them while I work")
        await click_when_shown(pilot, "#settings-updates")
        assert await until(pilot, lambda: bool(toasts(made, "error")))
        await _settings(pilot, "Updates Told once a day", "Load them while I work")


async def test_ac234_a_yes_in_the_settings_loads_now_and_off_ends_it(
    updater: Updater,
) -> None:
    updater.ahead_ends.clear()
    keep(_own(), checked_at=time.time())  # today's look is done
    made = _day()
    async with made.run_test(size=(100, 30), notifications=True) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await click_when_shown(pilot, "#settings-updates")
        assert await until(pilot, lambda: bool(updater.ahead))
        await _settings(pilot, "Updates Load while you work", "Turn updates off")
        assert not updater.ahead_stopped.is_set()
        await click_when_shown(pilot, "#settings-updates")
        assert await until(pilot, updater.ahead_stopped.is_set)
        assert await until(
            pilot, lambda: any("/update still does" in x for x in toasts(made))
        )
        await pilot.press("escape")
        await pilot.pause(0.4)
        assert NEW not in _log_text(made)
    assert kept(_own())["updates"] == "off"


# Q9: /privacy


@pytest.mark.parametrize(
    ("choice", "said"),
    [
        (None, "Once a day onex asks pypi.org for a newer version."),
        ("tell", "Once a day onex asks pypi.org for a newer version."),
        (
            "load",
            "Once a day onex asks pypi.org for a newer version and loads it from"
            " files.pythonhosted.org while you work.",
        ),
        ("off", "onex asks pypi.org for a newer version only when you type /update."),
    ],
)
async def test_ac234_privacy_says_which_address_is_asked_and_when(
    updater: Updater, choice: str | None, said: str
) -> None:
    if choice:
        keep(_own(), updates=choice)
    made = app()
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await command(pilot, "privacy")

        def row() -> str:
            return " ".join(text_in(made, one(made, "#pupdates")).split())

        assert await until(pilot, lambda: said in row()), row()
        assert "Setup asks models.dev for prices. Neither gets a task" in row()
    assert updater.plans == []
    assert cli_tui._update_checked_today() is False
