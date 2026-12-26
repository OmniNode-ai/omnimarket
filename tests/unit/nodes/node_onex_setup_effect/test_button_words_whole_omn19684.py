# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19684: a button that changes its words draws the new ones in full.

Failure modes, listed before the code:
  B1 the motion switch keeps the width of "Turn motion on" and cuts "Turn motion off"
  B2 the notification switch keeps the width of "Turn notifications on" and cuts "off"
  B3 signed in after the page said Sign in, the button cuts "Sign out"
  B4 the key window's Test button, after a passing test, cuts "Choose models"

Each test draws the button with the shorter words first, then changes them, and reads
what the screen draws inside the button. B3 and B4 fail without the fix. B1 and B2 pass
without it too (their panel is laid out again for another reason) and guard those buttons.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import NotificationStore
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SettingsScreen
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    settle,
    start,
    text_in,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
    _enter,
)
from tests.unit.nodes.node_onex_setup_effect.test_welcome_motion_omn26620 import (
    _home,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WORDS = tui_design().words
SIZE = (120, 40)


@pytest.fixture(autouse=True)
def switches(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test keeps its switches in its own file."""
    path = tmp_path / "tui-notifications.json"
    monkeypatch.setattr(NotificationStore, "_path", staticmethod(lambda: path))


async def _drawn(
    pilot: Pilot[int], the_app: OnexTui, selector: str, words: str
) -> None:
    """``selector`` says ``words``, and the screen draws all of them."""
    button = the_app.screen.query_one(selector, Button)
    assert await until(pilot, lambda: str(button.label) == words), str(button.label)
    await settle(pilot)
    assert words in text_in(the_app, button), text_in(the_app, button)


async def test_b1_turning_motion_off_draws_in_full() -> None:
    assert NotificationStore.save_motion(False)
    made = _home()
    async with made.run_test(size=SIZE) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await _drawn(pilot, made, "#settings-motion", WORDS["settings_motion_turn_on"])
        made.screen.query_one("#settings-motion", Button).press()
        await _drawn(pilot, made, "#settings-motion", WORDS["settings_motion_turn_off"])


async def test_b2_turning_notifications_off_draws_in_full() -> None:
    made = _home()
    made.desktop_notifications = False
    async with made.run_test(size=SIZE) as pilot:
        await start(pilot)
        made.desktop_notifications = False
        await command(pilot, "settings")
        selector = "#settings-notify"
        await _drawn(pilot, made, selector, WORDS["settings_notifications_turn_on"])
        made.screen.query_one(selector, Button).press()
        await _drawn(pilot, made, selector, WORDS["settings_notifications_turn_off"])


async def test_b3_sign_out_after_sign_in_draws_in_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    account: list[str | None] = [None]

    def view(_env: object, _say: object) -> Mapping[str, object]:
        return {
            "account": account[0],
            "environment": "prod",
            "dashboard": "dashboard.example.test",
            "environments": ["prod"],
        }

    monkeypatch.setattr(cli_tui, "settings_view", view)
    made = _home()
    async with made.run_test(size=SIZE) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await _drawn(pilot, made, "#settings-signout", WORDS["settings_sign_in"])
        account[0] = "sample.person@example.test"
        screen = made.screen
        assert isinstance(screen, SettingsScreen)
        screen.run_worker(screen._read(None), exclusive=True, group="settings")
        await _drawn(pilot, made, "#settings-signout", WORDS["settings_sign_out"])


async def test_b4_choose_models_after_a_passing_test_draws_in_full() -> None:
    made, _backend = _app()
    async with made.run_test(size=SIZE) as pilot:
        await _enter(pilot, made, "anthropic")
        await _drawn(pilot, made, "#ks-save", WORDS["add_test_button"])
        made.screen.query_one("#ks-field", Input).value = "sample-" + "x" * 30
        await _drawn(pilot, made, "#ks-save", WORDS["add_choose_models"])
