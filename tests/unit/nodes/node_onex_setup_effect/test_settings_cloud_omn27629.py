# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 (ruling 2026-12-15): Settings says what needs a sign-in.

Failure modes:
  E1  a customer on prod is offered "Switch to dev / staging".
  E2  onex --dev offers a switch the run's own flag would undo.
  E3  someone left on dev by an earlier choice has no way back to prod.
  E4  the page never says local work needs no sign-in, or how cloud stands.
  E5  signed out, the account button still says Sign out and runs logout.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from textual.widgets import Button

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

THREE = ["dev", "staging", "prod"]


def _view(
    monkeypatch: pytest.MonkeyPatch, environment: str, account: str | None
) -> None:
    def view(_env: object, _say: object) -> Mapping[str, object]:
        return {
            "account": account,
            "environment": environment,
            "dashboard": "dashboard.example.test",
            "environments": THREE,
        }

    monkeypatch.setattr(cli_tui, "settings_view", view)


def _buttons(the_app: cli_tui.OnexTui) -> dict[str, Button]:
    return {str(b.label): b for b in the_app.screen.query(Button)}


async def _settings(the_app: cli_tui.OnexTui) -> str:
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await settle(pilot, 6)
        return screen_text(the_app) + "\n" + "\n".join(_buttons(the_app))


async def test_e1_prod_offers_no_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    _view(monkeypatch, "prod", "sample.person@example.test")
    text = await _settings(app())
    assert "Environment" in text, text
    assert tui_design().words["settings_switch"] not in text, text
    assert "staging" not in text, text


async def test_e2_a_flagged_run_offers_no_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    _view(monkeypatch, "dev", "sample.person@example.test")
    text = await _settings(app())
    assert tui_design().words["settings_switch"] not in text, text


async def test_e3_left_on_dev_gets_the_way_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    _view(monkeypatch, "dev", "sample.person@example.test")
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await settle(pilot, 6)
        assert "env-prod" in {b.id for b in the_app.screen.query(Button)}


async def test_e4_local_and_cloud_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    monkeypatch.setattr(cli_tui, "cloud_ready", lambda: False)
    _view(monkeypatch, "prod", "sample.person@example.test")
    text = await _settings(app())
    assert "No sign-in needed" in text, text
    assert "Not set up yet" in text, text
    monkeypatch.setattr(cli_tui, "cloud_ready", lambda: True)
    text = await _settings(app())
    assert "Ready" in text, text


async def test_e5_signed_out_the_button_signs_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    _view(monkeypatch, "prod", None)
    words = tui_design().words
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        await settle(pilot, 6)
        buttons = _buttons(the_app)
        assert words["settings_sign_out"] not in buttons, list(buttons)
        buttons[words["settings_sign_in"]].press()
        await settle(pilot, 8)
        # The sign-in starts at once (its screen shows the link and the code),
        # and nothing signs anyone out.
        assert [c for c in backend.calls if c[:1] == ("login",)], backend.calls
        assert ("logout",) not in backend.calls, backend.calls
