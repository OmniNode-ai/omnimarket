# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The renamed tab is named everywhere, and Providers' keys and window (OMN-26620).

The operator 2026-12-04: "rename just config tab to Providers"; and, on the
full mockups, "do it in best way with proper space" (AC67, AC79).

Failure modes:
  V1  a sentence, the welcome guide or the ? keys window still says Config.
  V2  PageUp and PageDown scroll the Details and the ? keys window omits them.
  V3  the remove window lacks a blank row under its title or above its buttons,
      or its buttons are not at the right.
  V4  the ? keys window has three columns of padding, not two (review finding 8).
  V5  its footer tells you to type a task there, which it has no field for
      (review finding 9).
"""

from __future__ import annotations

import re

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    model_entry,
    offline,
    one,
    screen_lines,
    selection,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return []


def test_no_words_name_a_config_tab() -> None:
    """V1: every word the app can show; /config, the command, stays."""
    said = _strings(tui_design().model_dump())
    old = [s for s in said if re.search(r"\bConfig\b", s)]
    assert not old, old
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
    assert not [s for s in said if "Providers tab" in s]
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    renamed = [s for s in said if "on Providers (/config)" in s]
    assert len(renamed) >= 6, renamed


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_keys_window_lists_the_page_keys(size: tuple[int, int]) -> None:
    """V1, V2."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("question_mark")
        await settle(pilot)
        assert type(the_app.screen).__name__ == "KeysScreen"
        seen = "\n".join(screen_lines(the_app))
        panel = one(the_app, "#keys-panel")
        for _ in range(4):
            panel.scroll_page_down(animate=False)
            await settle(pilot, 3)
            seen += "\n" + "\n".join(screen_lines(the_app))
        assert "Providers" in seen, seen
        # Amended 2026-12-05 (key audit 1, 3): pgup, pgdn, lowercase.
        assert re.search(r"pgup\s+scroll the details up", seen), seen
        assert re.search(r"pgdn\s+scroll the details down", seen), seen


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_keys_window_padded_two(size: tuple[int, int]) -> None:
    """V4 (AC79)."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await pilot.press("question_mark")
        await settle(pilot)
        panel = one(the_app, "#keys-panel").region
        line = next(row for row in screen_lines(the_app) if "Everywhere" in row)
        inside = line[panel.x + 1 :]
        assert len(inside) - len(inside.lstrip()) == 2, line


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_keys_window_has_its_own_hint(size: tuple[int, int]) -> None:
    """V5 (AC63)."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await pilot.press("question_mark")
        await settle(pilot)
        await pilot.press("end")
        await settle(pilot, 12)
        shown = "\n".join(screen_lines(the_app))
        assert "Type a task" not in shown, shown
        assert "esc back · ? keys" in text_in(the_app, one(the_app, "#keys-panel"))


def _only_openrouter():
    entry = model_entry("google/gemini-3-flash")
    return selection().model_copy(
        update={"entries": (entry,), "first": ("openrouter", entry.model_id)}
    )


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
@pytest.mark.parametrize("last", [False, True], ids=["remove", "the last one"])
async def test_remove_window_spaced(size: tuple[int, int], last: bool) -> None:
    """V3 (AC79)."""
    the_app = app(chosen=_only_openrouter) if last else app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("x")
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == "RemoveProviderScreen"
        box = one(the_app, "#rm-box").region
        question = one(the_app, "#rm-question").region
        yes = one(the_app, "#rm-yes").region
        lines = screen_lines(the_app)
        inner = [
            line[box.x + 1 : box.right - 1]
            for line in lines[box.y + 1 : box.bottom - 1]
        ]
        assert not inner[0].strip(), inner
        assert inner[1].strip(), inner
        assert not inner[-1].strip(), inner
        assert yes.y == question.bottom + 1, (question, yes)
        assert not lines[yes.y - 1][box.x + 1 : box.right - 1].strip(), inner
        assert lines[yes.y - 2][box.x + 1 : box.right - 1].strip(), inner
        # Right-aligned: two cells of padding and the border after the last one.
        assert yes.right == box.right - 3, (yes, box)
        words = [line for line in inner if line.strip()]
        assert all(line.startswith("  ") for line in words), words
