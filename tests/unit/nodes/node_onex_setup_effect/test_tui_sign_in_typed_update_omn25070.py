# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typing /update on the sign-in screen with the keyboard (OMN-25070 0.0.4, B1).

Failure modes caught: the keys typed on the sign-in screen went nowhere and Enter
chose "sign in", so /update never ran; another slash command typed there ran
signed out (spec stop 14); quit typed there did not leave.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import SignInScreen
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    _app,
    _Disk,
    _Onex,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_update_command_omn25070 import (
    _Updater,
)

pytestmark = pytest.mark.unit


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


def _keys(text: str) -> list[str]:
    return ["slash" if c == "/" else "space" if c == " " else c for c in text]


async def test_b1_typing_update_and_enter_opens_the_update_flow(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        await pilot.press(*_keys("/update"), "enter")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        assert isinstance(app.screen, cli_tui.UpdateScreen)
        assert len(updater.plans) == 1
        assert onex.calls == []  # no sign-in was started


@pytest.mark.parametrize("typed", ["/settings", "/doctor", "/help", "/model", "hello"])
async def test_b1_another_command_typed_on_sign_in_does_not_run(
    disk: _Disk, updater: _Updater, typed: str
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys(typed), "enter")
        await pilot.pause(0.4)
        assert isinstance(app.screen, SignInScreen)
        assert updater.plans == []
        assert [c for c in onex.calls if c[0] != "login"] == []


async def test_b1_quit_typed_on_sign_in_leaves(disk: _Disk, updater: _Updater) -> None:
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press(*_keys("/quit"), "enter")
        await pilot.pause(0.4)
        assert app._exit


async def test_b1_enter_with_nothing_typed_still_signs_in(
    disk: _Disk, updater: _Updater
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert [c[0] for c in onex.calls][:1] == ["login"]
