# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What onex asks of the package index by itself, and what /update still has to do after that
(OMN-26620 AC234).

The onex TUI, the real update with the real uv, and a package index on this computer that
counts what it is asked and what it sends.

Failure modes, listed before the code:
  E1  before a person allowed it the index is asked for more than the one page of onex; with
      the looks turned off it is asked at all.
  E2  once allowed, more is loaded than the files that differ, or they come as fast as the
      connection goes.
  E3  /update loads again what is here, or the switch takes as long as a load does.
  E4  a load that ended with onex begins from nothing at the next start.
"""

from __future__ import annotations

import time

import pytest
from textual.pilot import Pilot

from omnimarket.handlers.update_record import Choice, keep
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
)
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import (
    _CHANGED,
    _LARGE,
    _ONEX,
    machine,
)
from tests.e2e.test_onex_update_for_the_window_omn26620_a34 import Window, window
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import NEW, OLD
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    offline,
    screen_text,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text
from tests.unit.nodes.node_onex_setup_effect.tui_parts import (
    monkeypatch,
    tasks_begin_at_once,
)

# Shared fixtures.
__all__ = [
    "machine",
    "monkeypatch",
    "offline",
    "pytestmark",
    "tasks_begin_at_once",
    "window",
]

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_PAGE = "/pypi/omninode-onex/json"
_LOOK = [_PAGE, f"/pypi/omninode-onex/{NEW}/json", f"/files/{_ONEX}"]
_AVAILABLE = f"onex {NEW} is available. Type /update to update."
_LOADED = f"onex {NEW} is loaded. Type /update to switch to it."


@pytest.fixture
def index(window: Window, monkeypatch: pytest.MonkeyPatch) -> Window:
    """onex as it looks for a new version, with the index of this test as the public one."""
    here = window.machine
    monkeypatch.setattr(
        handler_onex_update, "service_endpoint_url", lambda _name: here.index.url
    )
    monkeypatch.setattr(
        cli_tui,
        "_updater",
        lambda: HandlerOnexUpdate(tool_env=here.live, home=here.home),
    )
    return window


def _morning(window: Window, choice: Choice | None) -> OnexTui:
    """onex on a new day, for a person who chose this about new versions."""
    if choice:
        keep(window.machine.home / ".onex", updates=choice)
    made = app()
    made._check_updates = True
    return made


async def _says(pilot: Pilot[int], words: str, seconds: float = 30) -> None:
    made = pilot.app
    assert isinstance(made, OnexTui)
    assert await until(pilot, lambda: words in _log_text(made), seconds), _log_text(
        made
    )


async def _asks_for_the_update(pilot: Pilot[int], words: str) -> None:
    made = pilot.app
    assert isinstance(made, OnexTui)
    await pilot.press(*"/update", "enter")
    assert await until(pilot, lambda: words in screen_text(made), 30), screen_text(made)
    await pilot.pause(0.6)


@pytest.mark.parametrize("choice", [None, "tell"])
async def test_ac234_until_it_is_allowed_one_page_is_read(
    index: Window, choice: Choice | None
) -> None:
    """E1."""
    made = _morning(index, choice)
    async with made.run_test(size=(100, 30)) as pilot:
        await _says(pilot, _AVAILABLE)
        await pilot.pause(1.0)
        assert index.machine.index.asked == [_PAGE]


async def test_ac234_turned_off_nothing_is_asked_until_update_is_typed(
    index: Window,
) -> None:
    """E1."""
    made = _morning(index, "off")
    async with made.run_test(size=(100, 30)) as pilot:
        await start(pilot)
        await pilot.pause(1.5)
        assert index.machine.index.asked == []
        await _asks_for_the_update(pilot, "Update now")
        assert index.machine.index.asked == _LOOK


async def test_ac234_once_allowed_the_switch_has_nothing_left_to_load(
    index: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2, E3."""
    here = index.machine
    monkeypatch.setattr(handler_onex_update, "_QUIET_SPEED", 500_000)
    made = _morning(index, "load")
    began = time.monotonic()
    async with made.run_test(size=(100, 30)) as pilot:
        await _says(pilot, _LOADED)
        load = time.monotonic() - began
        assert load > 0.8 * _LARGE / 500_000, "it takes the connection for itself"
        assert sorted(here.index.asked) == sorted(
            [*_LOOK, f"/files/{_ONEX}", f"/files/{_CHANGED}"]
        )
        assert here.onex() == f"onex {OLD}"

        here.index.asked.clear()
        await _asks_for_the_update(pilot, "Switch now")
        began = time.monotonic()
        await pilot.press("enter")
        assert await until(pilot, lambda: made.return_value == cli_tui.RESTART, 60)
    assert made.end_update() == ""
    switch = time.monotonic() - began
    assert switch < 30, "it waits for something, or loads the parts again"
    assert here.onex() == f"onex {NEW}"
    assert here.index.asked == _LOOK, "something was loaded for the switch"
    assert here.leftovers() == []


async def test_ac234_a_quiet_load_goes_on_at_the_next_start(
    index: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4."""
    here = index.machine
    monkeypatch.setattr(handler_onex_update, "_QUIET_SPEED", 500_000)
    made = _morning(index, "load")
    half = index.updater.parts_folder / f"{_CHANGED}.part"
    async with made.run_test(size=(100, 30)) as pilot:
        assert await until(
            pilot, lambda: half.exists() and half.stat().st_size > _LARGE // 2, 30
        )
    assert made.end_update() == ""
    there = half.stat().st_size
    here.index.sent.clear()
    again = _morning(index, None)
    async with again.run_test(size=(100, 30)) as pilot:
        await _says(pilot, _LOADED)
    whole = here.index.wheel("omnimarket", NEW).stat().st_size
    assert here.index.sent[_CHANGED] <= whole - there
    assert here.onex() == f"onex {OLD}"
