# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update behind the sign-in screen, and its echo (OMN-25070 0.0.4, items B1 and B3).

Driven headless through the real command tree, with the update handler replaced
by a stand-in so nothing is installed and no index is read.

Failure modes each test catches: /update refused while nobody is signed in, so an
onex whose sign-in is broken can never update itself; any other command or task
getting past the sign-in screen because /update was let through; quit refused
behind the sign-in screen; the y or Enter answer to /update's question refused
behind the sign-in screen; the sign-in screen closed or skipped by /update; the
command not echoed with the onex prompt mark in the transcript when /update runs,
or echoed when it did not run because a task is running.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from textual.pilot import Pilot
from textual.worker import Worker

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import SignInScreen
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexUpdateStatus,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    EMAIL,
    _app,
    _Disk,
    _Onex,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_update_command_omn25070 import (
    _Updater,
)

pytestmark = pytest.mark.unit

ECHO = "\N{HEAVY RIGHT-POINTING ANGLE QUOTATION MARK ORNAMENT} /update"


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    held = _Disk()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    return held


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Updater:
    fake = _Updater()
    monkeypatch.setattr(cli_tui, "_updater", lambda: fake)
    monkeypatch.setenv("HOME", str(tmp_path))
    return fake


async def _settle(
    pilot: Pilot[int], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


async def test_b1_update_runs_behind_the_sign_in_screen(
    disk: _Disk,
    updater: _Updater,
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        await app._run_prompt("/update")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        assert isinstance(app.screen, cli_tui.UpdateScreen)
        assert len(updater.plans) == 1
        assert updater.applied == 0  # still asked first
        await pilot.press("y")  # the answer keys work behind the screen too
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.RestartScreen))
        assert updater.applied == 1
        await pilot.press("l")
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
    updater: _Updater,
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
    updater: _Updater,
    typed: str,
) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await app._run_prompt(typed)
        await pilot.pause(0.3)
        assert app._exit


async def test_b3_update_is_echoed_as_the_typed_command(
    disk: _Disk,
    updater: _Updater,
) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await app._run_prompt("/update")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        text = _log_text(app)
        assert ECHO in text
        assert text.index(ECHO) < text.index("Installed version")  # before the answer


async def test_b3_the_echo_shows_behind_the_sign_in_screen_too(
    disk: _Disk,
    updater: _Updater,
) -> None:
    updater.status = EnumOnexUpdateStatus.CURRENT
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await app._run_prompt("/update")
        await _settle(pilot, lambda: "already installed" in _log_text(app))
        assert ECHO in _log_text(app)


async def test_b3_no_echo_when_a_running_task_stops_it(
    disk: _Disk,
    updater: _Updater,
) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        busy = asyncio.get_running_loop().create_future()
        app._active_task = cast("Worker[None]", busy)
        await app._run_prompt("/update")
        await pilot.pause(0.2)
        assert ECHO not in _log_text(app)
        assert updater.plans == []
        app._active_task = None
        busy.cancel()
