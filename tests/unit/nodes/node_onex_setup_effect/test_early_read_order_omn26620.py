# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The latest setup read wins while a tab is mounted (OMN-26620).

A tab opened before the setup was read is handed that first read, and can be
handed a refresh too, either one before the tab is built.

Failure modes this suite is written against (enumerated before the code):
  O1  the older first read is drawn over the newer refresh.
  O2  a held tab draws the same setup twice once it is built.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from textual.widget import Widget

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import model_entry

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]

_OLDER = ModelTuiSelection(entries=(model_entry("older-model"),))
_NEWER = ModelTuiSelection(entries=(model_entry("newer-model"),))


@pytest.mark.parametrize("held", [True, False], ids=["held", "built"])
@pytest.mark.parametrize("first_lands", ["before", "after"])
async def test_the_newer_read_is_the_one_shown(
    monkeypatch: pytest.MonkeyPatch, held: bool, first_lands: str
) -> None:
    """O1, O2."""
    original = Widget.mount_composed_widgets
    release, loaded = asyncio.Event(), asyncio.Event()
    screen: Any = None

    async def mount(self: Widget, widgets: list[Widget]) -> None:
        if self is screen:
            await release.wait()
        await original(self, widgets)

    async def load_selection() -> ModelTuiSelection:
        loaded.set()
        return _NEWER

    monkeypatch.setattr(Widget, "mount_composed_widgets", mount)
    made = sup.app()
    made.load_selection = load_selection
    drawn: list[str] = []
    async with made.run_test(size=(80, 24)) as pilot:
        await sup.settle(pilot, 4)
        screen = made._build_tab("model", ModelTuiSelection())
        screen.reading = True
        show = screen._show_selection

        def spy() -> None:
            drawn.extend(e.model_id for e in screen._selection.entries)
            show()

        screen._show_selection = spy
        if not held:
            release.set()
        pushed = made.push_screen(screen)
        if not held:
            await pushed
            await sup.settle(pilot)
        loaded.clear()
        if first_lands == "before":
            screen.selection_read(_OLDER)
            drawn.clear()
        screen.refresh_selection()
        await asyncio.wait_for(loaded.wait(), 10)
        if first_lands == "after":
            screen.selection_read(_OLDER)
        if held:
            release.set()
            await pushed
        await sup.settle(pilot)
        text = sup.screen_text(made)
    assert "newer-model" in text, text
    assert "older-model" not in text, text
    assert not screen.reading
    assert "older-model" not in drawn, drawn
    if held:
        assert drawn == ["newer-model"], drawn
