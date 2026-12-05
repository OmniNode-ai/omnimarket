# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The website blue on the terminal's own background (OMN-26620).

Failure modes:
  TC1  a Setup Guide title keeps another theme's colour.
  TC2  a truecolour terminal reached over ssh is drawn in 16 colours.
  TC3  an ansi theme is turned into the library's own colours.
  TC4  a theme paints its own background over the terminal's.
  TC5  lines meant to be invisible show over the terminal's background.
  TC6  a button is drawn as a broken black box.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    lines_of,
    screen_cells,
    span_of,
    text_of,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

THEMES = ("onex-dark", "onex-light")
# AC67 renamed the Config tab to Providers.
STEPS = ("Providers", "Model", "Delegation", "Dashboard")


@pytest.mark.parametrize(
    "order", [("onex-light", "onex-dark"), ("onex-dark", "onex-light")]
)
async def test_guide_titles_follow_the_theme(order: tuple[str, str]) -> None:
    """TC1."""
    the_app = app()
    async with the_app.run_test(size=(140, 44)) as pilot:
        await start(pilot, order[0])
        await start(pilot, order[1])
        for step, title in zip(
            ("config", "model", "delegation", "dashboard"), STEPS, strict=False
        ):
            rows = lines_of(the_app, the_app.query_one(f"#guide-{step}"))
            row = next(r for r in rows if title in text_of(r))
            said = span_of(row, title)
            assert all_in(said, token(order[1], "primary")), (step, said)


@pytest.mark.parametrize(
    "term", ["xterm-ghostty", "xterm-kitty", "wezterm", "alacritty"]
)
def test_ssh_without_colorterm_keeps_truecolour(
    term: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TC2."""
    monkeypatch.setenv("TERM", term)
    monkeypatch.setenv("COLORTERM", "x")
    monkeypatch.delenv("COLORTERM")
    the_app = app()
    assert the_app.console.color_system == "truecolor", the_app.console.color_system


def test_a_plain_terminal_is_not_promised_truecolour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TC2: other terminals are left as they say they are."""
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLORTERM", "x")
    monkeypatch.delenv("COLORTERM")
    assert app().console.color_system != "truecolor"


@pytest.mark.parametrize("theme", ["ansi-dark", "ansi-light", "textual-ansi"])
async def test_an_ansi_theme_keeps_the_terminals_colours(theme: str) -> None:
    """TC3."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        if theme not in the_app.available_themes:
            pytest.skip(f"{theme} is not offered")
        the_app.theme = theme
        await settle(pilot)
        converting = [
            f
            for f in the_app.get_line_filters()
            if type(f).__name__ == "ANSIToTruecolor"
        ]
        assert not converting, converting


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("page", ["welcome", "model"])
async def test_nothing_is_painted_behind_the_screen(page: str, theme: str) -> None:
    """TC4: a blank cell shows the theme's ground: onex-light the terminal's own
    background, onex-dark its own black (operator 2026-12-05)."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        if page != "welcome":
            await command(pilot, page)
        cells = screen_cells(the_app)
        painted = {c.bg for c in (cells[1][-30], cells[-2][-30], cells[20][1])}
        wanted = {"#111318"} if theme == "onex-dark" else {"terminal"}
        assert painted == wanted, painted


@pytest.mark.parametrize("theme", THEMES)
async def test_no_line_is_drawn_between_recent_tasks(theme: str) -> None:
    """TC5: with nothing painted, a separator in the background colour shows."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "delegation")
        rows = [
            text_of(r) for r in lines_of(the_app, the_app.screen.query_one("#recent"))
        ]
        assert not [r for r in rows if "─" in r or "━" in r], rows
        tasks = [i for i, r in enumerate(rows) if ":" in r]
        # AC76 lists recent tasks on consecutive rows.
        assert tasks[1] - tasks[0] == 1, rows


@pytest.mark.parametrize("theme", THEMES)
async def test_the_theme_button_is_one_filled_line(theme: str) -> None:
    """TC6: with nothing painted, the library's button edges show as a black box."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "settings")
        button = the_app.screen.query_one("#settings-theme")
        assert button.region.height == 1, button.region
        row = text_of(lines_of(the_app, button)[0])
        assert row.strip() == "Change theme", row
