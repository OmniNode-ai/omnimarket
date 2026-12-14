# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 38 (AC150): Settings has Account and Look
panels side by side, one title, real buttons and a way to sign out.

Failure modes:
  S38a  the title is drawn twice ("Settings  account, ..." then "Settings").
  S38b  the buttons are one-line text with no edge: they read as words.
  S38c  there is no sign-out on the page.
  S38d  "Environment dev" shows with one environment to choose from.
  S38e  the page's subtitle and the / menu's words for /settings disagree.
  S38f  with two environments the switch is gone.
"""

from __future__ import annotations

import pytest
from textual.widgets import Button

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    screen_lines,
    screen_text,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(80, 24), (120, 34), (200, 50)])
@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_settings_has_account_and_look_side_by_side(
    size: tuple[int, int], theme: str
) -> None:
    """S38a, S38b, S38c, S38d."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "settings")
        shown = panels(the_app)
        account = shown.get(words["settings_account_title"])
        look = shown.get(words["settings_look_title"])
        assert account is not None, list(shown)
        assert look is not None, list(shown)
        assert account.region.y == look.region.y, (account.region, look.region)
        assert look.region.x > account.region.right - 1, (account.region, look.region)
        text = screen_text(the_app)
        assert text.count(words["settings_title"]) == 1, text
        assert "sample.person@example.test" in text
        assert "Environment" not in text, text
        lines = screen_lines(the_app)
        labels = {str(b.label): b for b in the_app.screen.query(Button)}
        for key in (
            "settings_sign_out",
            "settings_theme_button",
            "settings_notifications_turn_off",
        ):
            button = labels.get(words[key])
            assert button is not None, (key, list(labels))
            region = button.region
            assert region.height == 3, (key, region)
            assert lines[region.y][region.x] == "╭", (key, lines[region.y])
            assert words[key] in lines[region.y + 1], (key, lines[region.y + 1])


async def test_sign_out_runs_onex_logout() -> None:
    """S38c."""
    words = tui_design().words
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        button = next(
            b
            for b in the_app.screen.query(Button)
            if str(b.label) == words["settings_sign_out"]
        )
        button.press()
        await settle(pilot, 16)
        assert ("logout",) in backend.calls, backend.calls


async def test_two_environments_keep_the_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S38f."""
    monkeypatch.setattr(
        cli_tui,
        "settings_view",
        lambda _env, _say: {
            "account": "sample.person@example.test",
            "environment": "dev",
            "dashboard": "dashboard.example.test",
            "environments": ["dev", "prod"],
        },
    )
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        text = screen_text(the_app)
        assert "Environment" in text, text
        assert "prod" in text, text


def test_one_subtitle_for_settings_everywhere() -> None:
    """S38e: the page, the / menu and /help say the same three things."""
    design = tui_design()
    about = design.words["about_settings"]
    assert design.palette.hints["settings"] == about
    helps = [s.help for s in design.shortcuts if list(s.path) == ["settings"]]
    assert helps
    assert all(about in h.lower() for h in helps), helps
