"""OMN-26620: keys typed right after Enter (real-terminal replay, 2026-11-25:
separate keystrokes with no pause between them).

  K1  /model, Enter, Tab, Tab: the Tabs reach the main screen before the
      Model tab opens, so the user ends on Model instead of Dashboard.
  K2  /dashboard, Enter, Esc, /delegation, Enter: the Esc reaches the main
      screen, Dashboard opens afterwards and swallows the next command.
"""

from __future__ import annotations

import asyncio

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


@pytest.fixture(autouse=True)
def _hold_until_the_command_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests judge the order the held keys replay in, not the one second
    after which the app lets held keys through unasked. On a loaded runner
    /dashboard takes longer than that second to open, the timer released Esc to
    the main screen, and the main screen swallowed it (Tests (Split 5/20)).
    The keys still go through the moment the command has answered."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 60.0)


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(models=2, delegation="off")


def _burst(app: OnexTui, keys: str) -> None:
    """Every key queued at once, as a terminal delivers fast typing: nothing
    is handled between them."""
    for char in keys:
        app.post_message(events.Key(_NAMED.get(char, char), char))


async def _run(keys: str, want: type) -> object:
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
        # allows (Tests (Split 13/20) read the main screen before the second
        # screen of K2 had opened): wait, up to twenty seconds of wall time,
        # until the screen the keys lead to is up, then until it has held still
        # for 12 pauses in a row. A swallowed command never opens it.
        loop = asyncio.get_running_loop()
        started = loop.time()
        while not isinstance(app.screen, want) and loop.time() - started < 20.0:
            await pilot.pause(0.01)
        held, seen = 0, app.screen
        for _ in range(400):
            await pilot.pause(0.01)
            if app.screen is seen:
                held += 1
                if held >= 12:
                    break
            else:
                held, seen = 0, app.screen
        return app.screen


async def test_tabs_typed_right_after_enter_move_between_tabs() -> None:
    """K1."""
    assert isinstance(await _run("/model\r\t\t", DashboardScreen), DashboardScreen)


async def test_esc_and_a_command_typed_right_after_enter() -> None:
    """K2."""
    assert isinstance(
        await _run("/dashboard\r\x1b/delegation\r", DelegationScreen), DelegationScreen
    )


async def test_a_command_after_esc_waits_until_the_tab_has_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K2 on a loaded runner: Esc closes the Dashboard late. The keys after it
    were replayed once the screen had refreshed, while the Dashboard was still
    open, and it swallowed the "/" of the next command (Tests (Split 5/20): the
    rest was run as a task). They wait for the tab to close."""

    def close_late(self: DashboardScreen) -> None:
        self.set_timer(0.5, self._close)

    monkeypatch.setattr(DashboardScreen, "action_cancel", close_late)
    assert isinstance(
        await _run("/dashboard\r\x1b/delegation\r", DelegationScreen), DelegationScreen
    )
