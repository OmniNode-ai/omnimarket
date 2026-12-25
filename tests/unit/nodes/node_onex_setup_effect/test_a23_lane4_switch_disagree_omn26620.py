# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 26 (AC138): a switch whose result and the state
read again disagree says so in one amber line, with no green tick.

Failure modes this catches: onex turns delegation off, Claude Code still reports
it on, and the tab shows "✓ Claude Code delegation is off." beside a crossed
step; the dashboard stop answers success while the dashboard still runs, and the
page says "✓ Dashboard stopped."
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    DelegationScreen,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as d

pytestmark = pytest.mark.unit

# Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-04):
# the switch, heading and words agree on what the command made, and ask
# for a restart, with no amber line and no tick.
STILL_ON = "Delegation is off. Restart Claude Code to stop using it."
STILL_OFF = "Delegation is on. Restart Claude Code to start using it."
NOT_STOPPED = "! The dashboard did not stop. Press s to try again, or run /doctor."


async def _switch(read: str, on: bool) -> str:
    """Flip delegation on the Delegation tab while status keeps reading ``read``."""
    the_app = d.app(delegation=read)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await d.start(pilot)
        await d.command(pilot, "delegation")
        assert isinstance(the_app.screen, DelegationScreen)
        the_app.screen.set_all(on)
        await pilot.press("ctrl+s")
        await d.settle(pilot, 12)
        # The Claude Code panel's text, its wrapped lines joined.
        panel = [
            line.split("│")[1].strip()
            for line in d.screen_lines(the_app)
            if line.count("│") >= 2
        ]
        return " ".join(" ".join(panel).split())


async def test_off_that_claude_code_still_reports_on_is_one_amber_line() -> None:
    said = await _switch("hook", on=False)
    assert STILL_ON in said, said
    assert "✓ Claude Code delegation is off" not in said, said


async def test_on_that_claude_code_still_reports_off_is_one_amber_line() -> None:
    said = await _switch("off", on=True)
    assert STILL_OFF in said, said
    assert "✓ Claude Code delegation is on" not in said, said


async def test_a_switch_that_agrees_keeps_its_tick() -> None:
    said = await _switch("hook", on=True)
    assert "still reports" not in said, said
    assert "✓ Claude Code delegation is on" in said, said


class _Stops(d.Backend):
    """A stop that answers success; status says running until ``stops``."""

    def __init__(self, *, stops: bool) -> None:
        super().__init__()
        self.stops = stops

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        code, out, err = await super().capture(argv, stdin)
        stopped = ("dashboard", "stop") in [tuple(a[:2]) for a in self.calls]
        if argv[:2] == ("dashboard", "status") and stopped and self.stops:
            return 0, json.dumps({"status": "unavailable"}), ""
        return code, out, err


async def _stop(stops: bool) -> tuple[str, str]:
    the_app = d.app(_Stops(stops=stops))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await d.start(pilot)
        await d.command(pilot, "dashboard")
        assert isinstance(the_app.screen, DashboardScreen)
        await d.settle(pilot)
        await pilot.press("s")
        await d.settle(pilot, 12)
        return d.screen_text(the_app), "\n".join(d.toasts(the_app))


async def test_a_stop_that_left_it_running_is_one_amber_line() -> None:
    shown, toasts = await _stop(stops=False)
    assert NOT_STOPPED in shown + toasts, (shown, toasts)
    assert "✓ Dashboard stopped" not in shown, shown


async def test_a_stop_that_stopped_says_stopped() -> None:
    shown, _ = await _stop(stops=True)
    assert "Dashboard stopped" in shown, shown
    assert "did not stop" not in shown, shown
