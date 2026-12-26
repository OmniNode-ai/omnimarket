# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25, AC166: every onex TUI window answers esc and ?.

Amendment 23 item 1 says ? works in every window. The key-rule tests check
pages; nothing checked windows, and the theme picker answered esc only.

Failure modes this catches:
1. A new window (ModalScreen) is added with esc and no ?, or the other way.
2. A window loses a binding through a refactor of its BINDINGS list.
3. ? in the theme picker does nothing, or opens a page without its keys.
"""

from __future__ import annotations

import inspect

import pytest
from textual.screen import ModalScreen
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.tui_parts import modules

__all__ = ["offline"]  # the shared autouse fixture: no network, a sample sign-in


def _windows() -> list[type[ModalScreen[object]]]:
    """Every window the onex TUI defines that is opened as itself (not only a base)."""
    found = [
        cls
        for part in modules()
        for _, cls in inspect.getmembers(part, inspect.isclass)
        if issubclass(cls, ModalScreen) and cls.__module__ == part.__name__
    ]
    return [
        cls
        for cls in found
        if not any(o is not cls and issubclass(o, cls) for o in found)
    ]


def _keys(cls: type[ModalScreen[object]]) -> set[str]:
    keys: set[str] = set()
    for klass in cls.__mro__:
        for binding in vars(klass).get("BINDINGS", []):
            key = binding.key if hasattr(binding, "key") else binding[0]
            keys.update(part.strip() for part in key.split(","))
    return keys


def test_there_are_windows_to_check() -> None:
    """Positive control: the finder sees the windows, the theme picker among them."""
    names = {cls.__name__ for cls in _windows()}
    assert len(names) >= 10, names
    assert "ThemePickScreen" in names


@pytest.mark.parametrize("window", _windows(), ids=lambda cls: cls.__name__)
def test_every_window_answers_esc_and_question_mark(window: type) -> None:
    keys = _keys(window)
    assert "escape" in keys, f"{window.__name__} has no esc"
    assert "question_mark" in keys, f"{window.__name__} has no ?"


async def test_question_mark_in_the_theme_picker_opens_its_keys() -> None:
    made = app(Backend())
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        made.push_screen(cli_tui.ThemePickScreen())
        await settle(pilot)
        await pilot.press("question_mark")
        await settle(pilot)
        assert isinstance(made.screen, cli_tui.KeysScreen), type(made.screen)
        assert "keep the theme" in screen_text(made), screen_text(made)


async def test_question_mark_in_the_reset_window_opens_the_keys_page() -> None:
    """The reset window's typed word has focus; ? still opens the keys page and is
    not typed into the word (AC166)."""
    made = app(Backend())
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        made.push_screen(cli_tui.ResetStackScreen())
        await settle(pilot)
        reset = made.screen
        await pilot.press("question_mark")
        await settle(pilot)
        assert isinstance(made.screen, cli_tui.KeysScreen), type(made.screen)
        assert reset.query_one("#reset-word", Input).value == ""
