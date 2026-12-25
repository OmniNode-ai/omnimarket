# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typing in the setup dialog's key or URL field must not crash the TUI (OMN-26613).

App queries run against the default (bottom) screen, which holds #palette. The
app's Input.Changed handler queried it for every Input in the app, including
#key and #url in the Config tab, so it raised NoMatches once the main screen
was gone from the stack. A tab swap still reading when Esc closed the tab could
do that: switch_screen popped the main screen.

Failure modes:
  N1/N2  the main screen has no #palette, then one character in #key / #url
         (NoMatches on dev).
  K1/K2  Esc during a tab swap, then the swap lands, then the Config tab and a
         character in #key / #url (ScreenStackError on dev).
  S1/S2  one character in #key / #url still starts the model search (control).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    OnexTui,
    ProvidersScreen,
    SetupScreen,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import until
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _open_config,
    _Runner,
)

pytestmark = pytest.mark.unit

_FIELDS = ["key", "url"]


async def _focus_field(app: OnexTui, pilot: Pilot[Any], field: str) -> Input:
    """Show and focus #key (a hosted provider) or #url (the local one)."""
    screen = app.screen
    assert isinstance(screen, SetupScreen)
    screen.query_one("#provider").value = (
        cli_tui._picker()[0].provider if field == "key" else "local"
    )
    await pilot.pause()
    widget = screen.query_one(f"#{field}", Input)
    for _ in range(
        100
    ):  # the provider change lands on its own message, later when loaded
        if widget.display:
            break
        await pilot.pause(0.05)
    assert widget.display
    widget.focus()
    # The focus lands on its own message, later when loaded, as the provider
    # change does: one pause can read the screen before it.
    assert await until(pilot, lambda: app.focused is widget), app.focused
    return widget


async def _swap_closed_by_esc(
    app: OnexTui, pilot: Pilot[Any], patch: pytest.MonkeyPatch
) -> None:
    """Start a swap to another tab, close the tab before the swap lands."""
    await app.switch_tab("delegation")  # Esc closes this page, so main is on top then
    await pilot.pause()
    gate = asyncio.Event()
    real = app.tab_screen

    async def slow(name: str) -> Any:  # the next tab's read is still running
        await gate.wait()
        return await real(name)

    patch.setattr(app, "tab_screen", slow)
    await pilot.press("tab")  # Delegation -> Dashboard: the swap waits on its read
    await pilot.pause()
    await pilot.press("escape")  # the user closes the page meanwhile
    # A key waits for the page being read, one second at most, so this read
    # takes longer than that: Esc is taken first, then the swap lands.
    assert await until(pilot, lambda: len(app.screen_stack) == 1), app.screen_stack
    main = app.screen
    gate.set()
    assert await until(pilot, lambda: app.screen is not main), app.screen_stack
    for _ in range(4):
        await pilot.pause()
    assert app.screen_stack[0] is main
    patch.setattr(app, "tab_screen", real)


@pytest.mark.parametrize("field", _FIELDS)
async def test_focus_field_waits_for_a_late_provider_change(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loaded runner handles the provider change after one pause (CI flake):
    the helper must still return the shown, focused field."""
    real = SetupScreen._show_fields

    def late(self: SetupScreen) -> None:
        self.set_timer(0.3, lambda: real(self))

    monkeypatch.setattr(SetupScreen, "_show_fields", late)
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        widget = await _focus_field(app, pilot, field)
        assert widget.display
        assert app.focused is widget


@pytest.mark.parametrize("field", _FIELDS)
async def test_focus_field_waits_for_a_late_focus(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The focus message reached late (CI flake: Input(id='url') wanted, None
    focused): the helper must still return the focused field."""
    real = Input.focus

    def late(self: Input, scroll_visible: bool = True) -> Input:
        self.set_timer(0.3, lambda: real(self, scroll_visible))
        return self

    monkeypatch.setattr(Input, "focus", late)
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        widget = await _focus_field(app, pilot, field)
        assert widget.display
        assert app.focused is widget


@pytest.mark.parametrize("field", _FIELDS)
async def test_typing_with_no_palette_on_the_main_screen_keeps_the_tui_running(
    field: str,
) -> None:
    """N1/N2: the ticket's crash, made directly."""
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        await app.default_screen.query_one("#palette").remove()
        widget = await _focus_field(app, pilot, field)
        await pilot.press("a")
        await pilot.pause()
        assert app.is_running
        assert widget.value.endswith("a")


@pytest.mark.parametrize("field", _FIELDS)
async def test_typing_after_a_tab_swap_raced_esc_keeps_the_tui_running(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K1/K2: the real route to a missing main screen."""
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        await _swap_closed_by_esc(app, pilot, monkeypatch)
        assert app.is_running
        assert len(app.screen_stack) >= 2  # the main screen is still under a tab
        for _ in range(4):  # Model -> Delegation -> Dashboard -> Docker -> Config
            if isinstance(app.screen, ProvidersScreen):
                break
            await pilot.press("tab")
            for _ in range(3):
                await pilot.pause()
        assert isinstance(app.screen, ProvidersScreen)
        await app.open_add_models()  # adding models again (OMN-26688)
        for _ in range(3):
            await pilot.pause()
        assert isinstance(app.screen, SetupScreen)
        widget = await _focus_field(app, pilot, field)
        await pilot.press("a")
        await pilot.pause()
        assert app.is_running
        assert widget.value.endswith("a")
        assert app.default_screen.query("#palette")  # the main screen kept it


async def test_the_palette_still_opens_from_the_main_prompt_after_a_raced_swap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 (AC2): after a tab swap raced by Esc, closing the tab leaves the main
    prompt, and `/` there still opens and filters the palette."""
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        await _swap_closed_by_esc(app, pilot, monkeypatch)
        while len(app.screen_stack) > 1:  # close whatever tab the swap opened
            await pilot.press("escape")
            await pilot.pause()
        app.query_one("#prompt", Input).focus()
        await pilot.press("slash")
        await pilot.pause()
        palette = app.query_one("#palette")
        assert palette.display
        await pilot.press("m", "o", "d")
        await pilot.pause()
        shown = [str(option.prompt) for option in palette.options]
        assert shown
        assert all("mod" in text for text in shown)


@pytest.mark.parametrize("field", _FIELDS)
async def test_enter_in_key_or_url_never_reaches_the_prompt_handler(
    field: str,
) -> None:
    """E1/E2 (AC3): Enter in #key or #url must not be taken as a prompt: no
    delegation call and nothing added to the prompt history, so a pasted key is
    never sent or remembered."""
    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        await _focus_field(app, pilot, field)
        history = list(app._history)  # the /config that opened this tab
        calls = len(runner.calls)
        await pilot.press("h", "e", "l", "p", "enter")
        await pilot.pause(1.0)
        assert app._history == history
        assert not [c for c in runner.calls[calls:] if c[:1] == ("delegate",)]
        assert app.is_running
