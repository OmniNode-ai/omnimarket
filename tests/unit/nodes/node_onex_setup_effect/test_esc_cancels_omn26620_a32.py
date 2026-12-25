# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One Esc cancels the running task (OMN-26620 AC210).

A note about an error stays on the screen until Esc. With one there, the first Esc took
the note away and nothing else, so the task ran on and cost on.

Failure modes, listed before the code:

E1  the first Esc takes the note away and the task runs on
E2  one Esc does two things where it has another use: it takes the note away and closes
    the menu over the prompt or the page on top as well
E3  the task is cancelled, but its result says something else than that
"""

from __future__ import annotations

import pytest
from textual.pilot import Pilot
from textual.widgets import Input
from textual.widgets._toast import Toast

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    STOPS,
    _app,
    _ask,
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]


async def _note(pilot: Pilot[int], the_app: OnexTui) -> None:
    the_app.toast("That did not work.", "error")
    assert await until(pilot, lambda: bool(the_app.screen.query(Toast)))


def _running(the_app: OnexTui) -> bool:
    return the_app._active_task is not None


@pytest.mark.parametrize("note", ["older than the task", "newer", "none"])
async def test_ac210_one_esc_cancels_the_running_task(
    models: _Models, note: str
) -> None:
    """E1, E3."""
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30), notifications=True) as pilot:
        await settle(pilot, 6)
        if note == "older than the task":
            await _note(pilot, the_app)
        await _ask(pilot, STOPS, lambda: len(models.sent) == 1)
        if note == "newer":
            await _note(pilot, the_app)
        assert _running(the_app)
        await pilot.press("escape")
        assert await until(pilot, lambda: not _running(the_app)), "it still runs"
        await settle(pilot, 4)
        assert "cancelled after" in screen_text(the_app)
        assert not the_app.screen.query(Toast), "the note is still there"


@pytest.mark.parametrize("over", ["the menu", "a page"])
async def test_ac210_an_esc_with_another_use_only_takes_the_note_away(
    models: _Models, over: str
) -> None:
    """E2: the next one closes what is open, and the one after it cancels the task."""
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30), notifications=True) as pilot:
        await settle(pilot, 6)
        main = the_app.screen
        await _ask(pilot, STOPS, lambda: len(models.sent) == 1)
        if over == "the menu":
            main.query_one("#prompt", Input).focus()
            await pilot.press("slash")
        else:
            the_app.push_screen(await the_app.tab_screen("settings"))
        await settle(pilot, 6)

        def is_open() -> bool:
            menu = bool(main.query_one("#palette").display)
            return menu if over == "the menu" else the_app.screen is not main

        assert is_open()
        await _note(pilot, the_app)
        await pilot.press("escape")
        await settle(pilot, 6)
        assert not the_app.screen.query(Toast)
        assert is_open(), "one Esc did two things"
        assert _running(the_app)
        await pilot.press("escape")
        assert await until(pilot, lambda: not is_open())
        assert _running(the_app)
        await pilot.press("escape")
        assert await until(pilot, lambda: not _running(the_app))
