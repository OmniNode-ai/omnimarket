# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: a prompt Input.Changed while another screen is active must not crash.

Failure modes:
  C1  the prompt's value changes while a tab or modal is on top: the app's
      handler ran query_one("#palette") on the active screen and raised
      NoMatches, which ended the TUI.
  C2  typing at launch, before and right after the first settle, raises.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from textual.css.query import NoMatches
from textual.widgets import Input, OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    ThemePickScreen,
)

pytestmark = pytest.mark.unit


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Last-Model", models=3, delegation="hook")


@pytest.fixture(autouse=True)
def _fresh_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui.ThemeStore, "_path", tmp_path / "theme")
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "launches")


async def _settle(pilot: object) -> None:
    for _ in range(4):
        await pilot.pause()


async def test_prompt_changed_while_a_modal_is_open_does_not_crash() -> None:
    """C1: the main prompt changes under a modal; the palette still answers after."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        await app.push_screen(ThemePickScreen())
        await _settle(pilot)
        prompt = app._main().query_one("#prompt", Input)
        prompt.value = "/he"
        await _settle(pilot)
        assert app.screen is not app._main()
        await pilot.press("escape")
        await _settle(pilot)
        palette = app._main().query_one("#palette", OptionList)
        assert palette.display
        assert palette.option_count > 0


async def test_typing_at_launch_is_accepted() -> None:
    """C2: keys typed straight away, with and without a settle, raise nothing."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press(*"/hel")
        await _settle(pilot)
        assert app._main().query_one("#prompt", Input).value == "/hel"


async def test_palette_is_queried_on_the_main_screen_not_the_active_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C1 on any textual: App.query_one answers for the active screen only on 0.89.1.

    Newer textual searches every screen, which hides the crash; this makes the
    app-level query behave as 0.89.1 does, so the handler must ask the main screen.
    """
    app = OnexTui(load_status=_ready)
    app_query_one = OnexTui.query_one

    def active_screen_only(self: OnexTui, selector: object, *args: object) -> object:
        if selector == "#palette" and self.screen is not self._main():
            raise NoMatches(f"No nodes match {selector!r} on {self!r}")
        return cast(Any, app_query_one)(self, selector, *args)

    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        await app.push_screen(ThemePickScreen())
        await _settle(pilot)
        monkeypatch.setattr(OnexTui, "query_one", active_screen_only)
        app._main().query_one("#prompt", Input).value = "/he"
        await _settle(pilot)
        assert app.screen is not app._main()
        assert app._main().query_one("#palette", OptionList).option_count > 0
