# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC200: the welcome's motion ends by itself.

Failure modes this catches:
  E1  it never ends: the welcome is drawn several times a second for as long as
      onex is open and no key is pressed.
  E2  it ends, and the next layout (a resize, the status read again) starts it anew.
  E3  its end is counted in frames, so on a slow machine it goes on for longer.
  E4  it ends in mid-move: an arrow stays lit, or a card's border stays dimmed.
  E5  the time a task is being typed, or another page is open, counts as well: the
      welcome is still when it shows again; or Motion turned on in Settings after
      the end shows nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_welcome_motion_omn26620 import (
    _held,
    _home,
    _press,
    _welcome,
    saved,
)

__all__ = ["offline", "pytestmark", "saved"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZE = (120, 40)
LIMIT = 10.0


class _Clock:
    """A clock that only the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _watched() -> tuple[OnexTui, _Clock, list[float]]:
    """onex with its welcome's motion on a clock of the test's, and when it is drawn."""
    the_app, clock = _home(), _Clock()
    drawn: list[float] = []
    motion: Any = the_app.welcome_motion
    redraw = motion._redraw

    def counted() -> None:
        drawn.append(clock.now)
        redraw()

    motion._redraw = counted
    motion.clock = clock
    return the_app, clock, drawn


async def _pass(
    the_app: OnexTui, pilot: Any, clock: _Clock, seconds: float, tick: float = 0.0
) -> None:
    """``seconds`` with no key: the timer's ticks, ``tick`` seconds apart."""
    tick = tick or tui_design().welcome.diagram.pulse_seconds
    end = clock.now + seconds
    while clock.now < end:
        clock.now += tick
        the_app.welcome_motion.advance()
    await settle(pilot, 2)


# E1, E3 -----------------------------------------------------------------------


@pytest.mark.parametrize("tick", [0.0, 1.0], ids=["as-designed", "slow-machine"])
async def test_ac200_the_motion_ends_and_draws_no_more(tick: float) -> None:
    the_app, clock, drawn = _watched()
    async with the_app.run_test(size=SIZE) as pilot:
        await start(pilot)
        _held(the_app)
        drawn.clear()
        await _pass(the_app, pilot, clock, LIMIT, tick)
        assert len(drawn) > 5, "it never moved"
        assert not the_app.welcome_motion.running
        drawn.clear()
        await _pass(the_app, pilot, clock, 60.0, tick)
        assert drawn == []


# E2 ---------------------------------------------------------------------------


async def test_ac200_a_new_layout_does_not_start_it_again() -> None:
    the_app, clock, drawn = _watched()
    async with the_app.run_test(size=SIZE) as pilot:
        await start(pilot)
        _held(the_app)
        await _pass(the_app, pilot, clock, LIMIT)
        drawn.clear()
        await pilot.resize_terminal(130, 38)
        await settle(pilot, 2)
        await the_app._refresh_status()
        await settle(pilot, 2)
        assert not the_app.welcome_motion.running
        assert drawn == []


# E4 ---------------------------------------------------------------------------


async def test_ac200_it_ends_as_the_still_welcome() -> None:
    still, _, _ = _watched()
    async with still.run_test(size=SIZE) as pilot:
        await start(pilot)
        assert still.welcome_motion.set_on(False)
        await settle(pilot, 2)
        at_rest = _welcome(still)
        assert still.welcome_motion.set_on(True)  # the switch is kept in a file
    the_app, clock, _ = _watched()
    async with the_app.run_test(size=SIZE) as pilot:
        await start(pilot)
        _held(the_app)
        await _pass(the_app, pilot, clock, 1.0)
        assert _welcome(the_app) != at_rest, "it already looks still"
        await _pass(the_app, pilot, clock, LIMIT)
        assert _welcome(the_app) == at_rest


# E5 ---------------------------------------------------------------------------


async def test_ac200_the_time_a_task_is_typed_does_not_count() -> None:
    the_app, clock, drawn = _watched()
    async with the_app.run_test(size=SIZE) as pilot:
        await start(pilot)
        _held(the_app)
        await _pass(the_app, pilot, clock, 1.0)
        await pilot.press("a")
        await _pass(the_app, pilot, clock, 60.0)
        await pilot.press("backspace")
        await settle(pilot, 2)
        drawn.clear()
        await _pass(the_app, pilot, clock, 2.0)
        assert drawn, "still after a minute of typing"
        await _pass(the_app, pilot, clock, LIMIT)
        assert not the_app.welcome_motion.running


async def test_ac200_motion_turned_on_in_settings_plays_again() -> None:
    the_app, clock, drawn = _watched()
    async with the_app.run_test(size=SIZE) as pilot:
        await start(pilot)
        _held(the_app)
        await _pass(the_app, pilot, clock, LIMIT)
        await command(pilot, "settings")
        for _ in range(2):  # off, then on
            _press(the_app)
            await settle(pilot, 4)
        assert the_app.welcome_motion.on
        await _pass(the_app, pilot, clock, 60.0)  # Settings is still open
        await pilot.press("escape")
        await settle(pilot, 4)
        _held(the_app)
        drawn.clear()
        await _pass(the_app, pilot, clock, 2.0)
        assert drawn, "Motion is on and the welcome is still"
        await _pass(the_app, pilot, clock, LIMIT)
        assert not the_app.welcome_motion.running
