"""OMN-26620: keys typed right after Enter (real-terminal replay, 2026-11-25:
separate keystrokes with no pause between them).

  K1  /model, Enter, Tab, Tab: the Tabs reach the main screen before the
      Model tab opens, so the user ends on Model instead of Dashboard.
  K2  /dashboard, Enter, Esc, /delegation, Enter: the Esc reaches the main
      screen, Dashboard opens afterwards and swallows the next command.
"""

from __future__ import annotations

import pytest
from textual import events

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    DelegationScreen,
    ModelTuiStatus,
    OnexTui,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _selected_rows,
)

pytestmark = pytest.mark.timeout(60)

_NAMED = {"\r": "enter", "\t": "tab", "\x1b": "escape", "/": "slash"}


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(models=2, delegation="off")


def _burst(app: OnexTui, keys: str) -> None:
    """Every key queued at once, as a terminal delivers fast typing: nothing
    is handled between them."""
    for char in keys:
        app.post_message(events.Key(_NAMED.get(char, char), char))


async def _run(keys: str, expect: type, monkeypatch: pytest.MonkeyPatch) -> object:
    # The product lets held keys through after one second so a command that
    # never answers cannot swallow them. A loaded CI runner opens a page later
    # than that (twelve copies of this file at once: the page opened after the
    # hold lapsed and the keys landed on the main screen), so the test holds
    # the keys until the page is on screen, which is what it is asserting.
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 30.0)
    app = OnexTui(
        root=_root,
        runner=_Runner([], by_command=_selected_rows(connection=False)),
        load_status=_status,
    )
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        _burst(app, keys)
        # A loaded runner opens screens later than a fixed count of pauses
        # allows: wait until the screen has held still for 12 pauses in a row.
        # The wait also does not end before the screen asked for is up, so a
        # page that opens slowly is waited for; the assert then names it.
        held, seen = 0, app.screen
        for _ in range(2000):
            await pilot.pause(0.01)
            if app.screen is seen:
                held += 1
                if held >= 12 and isinstance(app.screen, expect):
                    break
            else:
                held, seen = 0, app.screen
        return app.screen


async def test_tabs_typed_right_after_enter_move_between_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K1."""
    assert isinstance(
        await _run("/model\r\t\t", DashboardScreen, monkeypatch), DashboardScreen
    )


async def test_esc_and_a_command_typed_right_after_enter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K2."""
    screen = await _run("/dashboard\r\x1b/delegation\r", DelegationScreen, monkeypatch)
    assert isinstance(screen, DelegationScreen)
