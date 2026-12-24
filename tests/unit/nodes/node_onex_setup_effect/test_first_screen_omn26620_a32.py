# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first screen of onex: the big logo and three ways to start (OMN-26620 AC216).

Failure modes, listed before the code:

F1  the logo, a choice or the line of keys is missing or cut in one of the usual windows
F2  the first choice asks for an account or starts a sign-in
F3  a choice does something else than its words say
F4  after a failed sign-in the screen tells the person to take a choice it does not have
F5  a window made smaller cuts the choices, or moves the mark to another one
F6  /login inside onex asks how to start, which the person has decided long ago
"""

from __future__ import annotations

import pytest
from textual.pilot import Pilot
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    OnexTui,
    SignInScreen,
    welcome_renderable,
)
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_text, until
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    EMAIL,
    LOGIN,
    _app,
    _Disk,
    _Onex,
    _said,
    disk,
)

pytestmark = pytest.mark.unit

__all__ = ["disk", "pytestmark"]

_WINDOWS = [(60, 22), (60, 24), (80, 24), (100, 30), (130, 38)]
_WAYS = ["On this computer", "With OmniNode", "Quit"]
_KEYS = "↑↓ move · enter choose · ctrl+c quit"


async def _first(pilot: Pilot[int], app: OnexTui) -> OptionList:
    assert await until(pilot, lambda: isinstance(app.screen, SignInScreen))
    await pilot.pause(0.2)
    return app.screen.query_one("#gate-choices", OptionList)


def _all_there(app: OnexTui) -> None:
    """The whole logo, each choice in a row of its own, and the keys."""
    rows = screen_text(app).splitlines()
    logo = [row.strip() for row in welcome_renderable(diagram=False).plain.splitlines()]
    top = next(n for n, row in enumerate(rows) if logo[0] in row)
    for part, row in zip(logo[:5], rows[top : top + 5], strict=True):
        assert part in row, "\n".join(rows)
    chosen = [next(n for n, row in enumerate(rows) if way in row) for way in _WAYS]
    assert chosen == list(range(chosen[0], chosen[0] + 3)), "\n".join(rows)
    assert top + 4 < chosen[0]
    assert "No account" in rows[chosen[0]]
    assert "internet." in rows[chosen[0]]
    assert "dashboard." in rows[chosen[1]]
    assert any(_KEYS in row for row in rows[chosen[2] :]), "\n".join(rows)


@pytest.mark.parametrize("window", _WINDOWS)
@pytest.mark.parametrize("way", _WAYS)
async def test_ac216_logo_and_three_ways_in_every_window(
    disk: _Disk, window: tuple[int, int], way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1, F2, F3."""
    # onex's own rule: with the one the shared setup forces on, onex puts the screen
    # back within seconds, and a busy computer sees only that.
    monkeypatch.setattr(cli_tui, "sign_in_required", sign_in_cli.sign_in_required)
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=window) as pilot:
        choices = await _first(pilot, app)
        _all_there(app)
        assert choices.highlighted == 0
        await pilot.press(*["down"] * _WAYS.index(way), "enter")
        if way == "Quit":
            assert await until(pilot, lambda: app._exit)
            assert app.return_code == 0
        else:
            assert await until(pilot, lambda: not app.gated())
    assert onex.calls == ([LOGIN] if way == "With OmniNode" else [])
    assert disk.email == (EMAIL if way == "With OmniNode" else None)


@pytest.mark.parametrize("window", _WINDOWS)
async def test_ac216_after_a_failed_sign_in_the_choice_it_names_is_there(
    disk: _Disk, window: tuple[int, int]
) -> None:
    """F1, F4."""
    app = _app(_Onex(disk, code=1, stores=None))
    async with app.run_test(size=window) as pilot:
        await _first(pilot, app)
        await pilot.press("down", "enter")
        assert await until(pilot, lambda: "“With OmniNode”" in _said(app)), _said(app)
        await pilot.pause(0.2)
        _all_there(app)


async def test_ac216_a_smaller_window_keeps_the_choices_and_the_mark(
    disk: _Disk,
) -> None:
    """F5."""
    app = _app(_Onex(disk))
    async with app.run_test(size=(130, 38)) as pilot:
        choices = await _first(pilot, app)
        await pilot.press("down")
        for window in reversed(_WINDOWS):
            await pilot.resize_terminal(*window)
            await pilot.pause(0.3)
            _all_there(app)
            assert choices.highlighted == 1


async def test_ac216_a_window_too_narrow_for_the_logo_has_the_three_words(
    disk: _Disk,
) -> None:
    """F5."""
    app = _app(_Onex(disk))
    async with app.run_test(size=(40, 14)) as pilot:
        choices = await _first(pilot, app)
        assert [str(way.prompt).strip() for way in choices.options] == _WAYS
        rows = screen_text(app).splitlines()
        assert "██" not in "".join(rows)
        for words in ("How do you want to start?", *_WAYS):
            assert any(words in row for row in rows), "\n".join(rows)


async def test_ac216_login_inside_onex_does_not_ask_how_to_start(disk: _Disk) -> None:
    """F4, F6."""
    disk.email = EMAIL
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.4)
        disk.email = None
        onex.hang = True
        app.push_screen(SignInScreen(again=True))
        assert await until(pilot, lambda: "Waiting" in screen_text(app))
        assert "Sign in to OmniNode" in screen_text(app)
        assert "How do you want to start?" not in screen_text(app)
        await pilot.press("escape")
        assert await until(pilot, lambda: "“Sign in”" in _said(app)), _said(app)
        ways = app.screen.query_one("#gate-choices", OptionList).options
        assert [str(way.prompt).strip() for way in ways] == ["Sign in", "Close"]
