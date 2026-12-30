# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f5 (review g9): ANSI themes draw in the
terminal's own colours; Recent tasks and /resume lists stay on one line with
no scrollbar against their marks; heights and picker margins at more sizes.
Failure modes:
  F1a  an ANSI theme keeps onex-dark's truecolour words: "Settings" #E8EAF0
       is 1.20:1 on a light terminal, tabs #9AA1B1 2.59:1, success #4ADE80
       1.74:1 (AC155).
  F1b  the key words drawn before a theme switch stay pale after it while a
       window is open.
  F3   /resume with 40 tasks: a scrollbar thumb against the mark column (AC153).
  F4   page heights at 80x29 / 80x30, picker margins in the ANSI themes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from rich.color import ColorType

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    app,
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

ANSI = ("ansi-light", "ansi-dark")
PAGES = (
    "config",
    "model",
    "delegation",
    "dashboard",
    "docker",
    "settings",
    "resume",
    "theme",
)


def _truecolour(the_app: cli_tui.OnexTui) -> list[tuple[int, str, str]]:
    """Every drawn word whose colour is a truecolour value."""
    found = []
    for y, strip in enumerate(the_app.screen._compositor.render_strips()):
        for segment in strip:
            colour = segment.style.color if segment.style else None
            if (
                segment.text.strip()
                and colour is not None
                and colour.type is ColorType.TRUECOLOR
            ):
                found.append((y, segment.text.strip()[:24], colour.get_truecolor().hex))
    return found


def _tasks(count: int) -> tuple[PastTask, ...]:
    base = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    return tuple(
        PastTask(
            at=base - timedelta(hours=i),
            prompt=f"past task number {i}",
            answer="done",
            model=QWEN,
            ok=True,
            saved_usd=None,
        )
        for i in range(count)
    )


@pytest.mark.parametrize("theme", ANSI)
@pytest.mark.parametrize("page", PAGES)
async def test_ansi_page_has_no_truecolour_words(page, theme, monkeypatch):
    """F1a: every page in an ANSI theme."""
    monkeypatch.setattr(cli_tui, "read_history", lambda: _tasks(3))
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, page)
        found = _truecolour(the_app)
        assert not found, (page, theme, len(found), found[:8])


@pytest.mark.parametrize("theme", ANSI)
async def test_ansi_picker_has_no_truecolour_words(theme):
    """F1a: the provider's model picker window in an ANSI theme."""
    made, _ = _app()
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")
        made.theme = theme
        await _wait_for_models(pilot)
        await settle(pilot)
        found = _truecolour(made)
        assert not found, (theme, len(found), found[:8])


async def test_key_words_restyle_when_the_theme_changes_under_a_window():
    """F1b: drawn in onex-dark, switched to ansi-light with the window open."""
    made, _ = _app()
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")
        made.theme = "onex-dark"
        await _wait_for_models(pilot)
        await settle(pilot)
        key_line = 34 - 1
        # Positive control: onex-dark draws the key line in truecolour.
        assert [f for f in _truecolour(made) if f[0] == key_line]
        made.theme = "ansi-light"
        await settle(pilot, 10)
        found = [f for f in _truecolour(made) if f[0] == key_line]
        assert not found, (len(found), found[:8])


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_resume_list_has_no_scrollbar_against_the_marks(size, monkeypatch):
    """F3."""
    monkeypatch.setattr(cli_tui, "read_history", lambda: _tasks(40))
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        lines = screen_lines(the_app)
        rows = [ln for ln in lines if "past task number" in ln]
        assert rows, "\n".join(lines)
        mark = tui_design().glyphs.done
        for row in rows:
            after = row[row.index(mark) + 1 :] if mark in row else row
            assert not set(after) & set("▁▂▃▄▅▆▇█"), row


def _lowest(the_app: cli_tui.OnexTui) -> int:
    shown = [
        w
        for w in the_app.screen.query(".dp-panel, #tlist, #tpreview")
        if w.display and w.region.area and w.region.y > 3
    ]
    assert shown
    return max(w.region.bottom for w in shown)


@pytest.mark.parametrize("size", [(80, 29), (80, 30)])
@pytest.mark.parametrize("page", PAGES)
async def test_panels_reach_the_key_line_at_29_and_30_rows(page, size):
    """F4: lane 5's H40a at the heights either side of the 30-row step."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        lines = screen_lines(the_app)
        hint_y = one(the_app, "#hint").region.y
        # Amended 2026-12-06 (OMN-26620, screen review R1-13): a page that holds no
        # rows fits its panels to their content (AC205, AC206: these two as well).
        if page not in ("docker", "settings", "delegation", "dashboard"):
            assert _lowest(the_app) >= hint_y - 1, (page, size, "\n".join(lines))
        assert not lines[hint_y - 1].strip(), (page, lines[hint_y - 1])


@pytest.mark.parametrize("theme", ANSI)
@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_ansi_picker_window_has_margins(size, theme):
    """F4: w13's margins in the ANSI themes."""
    width, height = size
    made, _ = _app()
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "openrouter")
        made.theme = theme
        await _wait_for_models(pilot)
        await settle(pilot)
        window = made.screen.query_one("#form").region
        left, right = window.x, width - window.right
        top, bottom = window.y, (height - 1) - window.bottom
        assert min(left, right) >= 2, (size, window)
        assert min(top, bottom) >= 1, (size, window)
        assert abs(left - right) <= 1, (size, window)
        assert abs(top - bottom) <= 1, (size, window)
