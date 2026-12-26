# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update behind the sign-in screen (OMN-25070 0.0.4, item B1).

Driven headless through the real command tree, with the update handler replaced
by a stand-in so nothing is installed and no index is read.

Failure modes each test catches: /update refused while nobody is signed in, so an
onex whose sign-in is broken can never update itself; any other command or task
getting past the sign-in screen because /update was let through; quit refused
behind the sign-in screen; the y or Enter answer to /update's question refused
behind the sign-in screen; the sign-in screen closed or skipped by /update.

Amended 2026-12-25 (OMN-26620 AC232): /update opens one window and writes no lines among the
answers any more, so the echo above those lines (B3) is gone, and so are its three tests.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import SignInScreen
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_text
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    _app,
    _Disk,
    _Onex,
)
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    Updater,
    listing,
    ready,
    together,
    updater,
)

__all__ = ["pytestmark", "updater"]  # a shared fixture

pytestmark = pytest.mark.unit


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    held = _Disk()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    return held


async def _settle(
    pilot: Pilot[int], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


async def test_b1_update_runs_behind_the_sign_in_screen(
    disk: _Disk,
    updater: Updater,
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        await app._run_prompt("/update")
        await _settle(pilot, lambda: "Update now" in screen_text(app))
        assert isinstance(app.screen, cli_tui.UpdateWindow)
        assert len(updater.plans) == 1
        assert updater.applied == 0  # still asked first
        await pilot.pause(0.5)
        await pilot.press("enter")  # the answer keys work behind the screen too
        updater.say(listing(), together(), ready())
        await _settle(pilot, lambda: "Restart now" in screen_text(app))
        assert updater.applied == 1
        await pilot.pause(0.5)
        await pilot.press("escape")
        await pilot.pause(0.2)
        # Updating did not sign anybody in: the sign-in screen is still the gate.
        assert isinstance(app.screen, SignInScreen)
        assert app.gated()


@pytest.mark.parametrize(
    "typed",
    ["/settings", "/doctor", "/help", "/dashboard", "/model", "/update now", "hello"],
)
async def test_b1_every_other_command_still_needs_sign_in(
    disk: _Disk,
    updater: Updater,
    typed: str,
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await app._run_prompt(typed)
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        assert updater.plans == []
        assert [c for c in onex.calls if c[0] != "login"] == []


@pytest.mark.parametrize("typed", ["/quit", "quit"])
async def test_b1_quit_is_allowed_behind_the_sign_in_screen(
    disk: _Disk,
    updater: Updater,
    typed: str,
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await app._run_prompt(typed)
        await pilot.pause(0.3)
        assert app._exit
