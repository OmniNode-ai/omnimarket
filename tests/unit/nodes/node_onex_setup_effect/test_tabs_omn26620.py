# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tabs across the top on every page, no sidebar (OMN-26620).

Operator 2026-12-04, three times: tabs on top, not at the side.

Failure modes:
  TB1  a page still has a sidebar, or no tab row.
  TB2  the tab row loses a tab name or the account, or does not fit 80 columns.
  TB3  a section needing attention has no dot, or a dot of the wrong colour.
  TB4  title, panels or hint line do not use the width the rail gave up.
  TB5  the title sits against the tab row, with no blank line.
  TB6  a two-panel page leaves one column stopping short of the other.
  TB7  signed out is not said, or delegation off is not visible.
  TB8  a click on a tab does not open it.
  TB9  the open tab looks like the list highlight, or its text is hard to read
       (amendment 8: a filled #2563EB block, white text).
  TB10 a healthy tab shows a green or empty circle (amendment 8: dots only
       for not tested and not working).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    LOCAL_URL,
    QWEN,
    app,
    command,
    model_entry,
    offline,
    one,
    screen_lines,
    screen_text,
    selection,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    contrast,
    lines_of,
    same_colour,
    span_of,
    text_of,
    token,
    tokens,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

TABS = ("Config", "Model", "Delegation", "Dashboard", "Docker")
#: Settings is a page with the row, and no tab of its own.
PAGES = (*(name.lower() for name in TABS), "settings")
SIZES = [(140, 40), (80, 24)]
THEMES = ("onex-dark", "onex-light")
SUBTITLES = {
    "config": "providers and keys",
    "model": "which model every task tries first",
    "delegation": "let Claude Code hand tasks to your models",
    "dashboard": "usage, cost and savings",
    "docker": "optional: the full self-hosted stack",
    "settings": "account, look and notifications",
}


def _top(the_app) -> str:
    return screen_lines(the_app)[0].rstrip()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", PAGES)
async def test_every_page_has_the_tab_row(page: str, size: tuple[int, int]) -> None:
    """TB1, TB2, TB5."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        assert not list(the_app.screen.query("#sidebar"))
        top = _top(the_app)
        assert top.lstrip().startswith("Config"), top
        at = [top.index(name) for name in TABS]
        assert at == sorted(at), top
        if size[0] >= 100:
            assert top.endswith("● Sample Person"), top
        else:
            assert top.endswith("●"), top
            assert "Sample" not in top, top
        assert len(top) <= size[0] - 1, top
        lines = screen_lines(the_app)
        assert not lines[1].strip(), lines[1]
        assert lines[2].strip().startswith(page.title()), lines[2]
        if size[0] >= 100:
            assert SUBTITLES[page] in lines[2], lines[2]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", PAGES)
async def test_every_page_uses_the_whole_width(
    page: str, size: tuple[int, int]
) -> None:
    """TB4."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        for selector in ("#page-title", "#hint"):
            line = text_in(the_app, one(the_app, selector)).split("\n")
            shown = next(part for part in line if part.strip())
            widget = one(the_app, selector).region
            assert widget.x + len(shown) - len(shown.lstrip()) <= 2, (selector, shown)
        edges = [
            panel.region
            for panel in the_app.screen.query(".dp-panel")
            if panel.display and panel.region.area
        ]
        if edges:
            assert min(r.x for r in edges) <= 1, edges
            assert max(r.right for r in edges) == size[0], edges


@pytest.mark.parametrize(
    ("page", "left", "right"),
    [
        ("config", "#providers-panel", "#details-panel"),
        ("model", "#models-panel", "#model-details"),
        ("delegation", "#today-panel", "#where-panel"),
    ],
)
async def test_both_columns_reach_the_same_line(
    page: str, left: str, right: str
) -> None:
    """TB6."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        a, b = one(the_app, left).region, one(the_app, right).region
        assert a.bottom == b.bottom, (a, b)
        assert a.bottom >= 40 - 2, a


@pytest.mark.parametrize("theme", THEMES)
async def test_a_tab_needing_attention_has_a_dot(theme: str) -> None:
    """TB3, amendment 8: a model not working gives Model a red dot; delegation
    on is healthy and gives none."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        row = lines_of(the_app, one(the_app, "#tab-model"))[0]
        assert "Model ●" in text_of(row), text_of(row)
        assert all_in(span_of(row, "●"), token(theme, "error")), row
        healthy = text_of(lines_of(the_app, one(the_app, "#tab-delegation"))[0])
        assert "●" not in healthy, healthy
        assert "○" not in healthy, healthy


@pytest.mark.parametrize("size", SIZES)
async def test_delegation_off_has_no_dot(size: tuple[int, int]) -> None:
    """TB7, amendment 8: delegation off is a choice, not a problem: no circle."""
    the_app = app(delegation="off")
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        shown = text_of(lines_of(the_app, one(the_app, "#tab-delegation"))[0])
        assert "○" not in shown, shown
        assert "●" not in shown, shown


@pytest.mark.parametrize("size", SIZES)
async def test_signed_out_is_said(size: tuple[int, int]) -> None:
    """TB7."""
    the_app = app(signed_in=False)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        if not list(the_app.screen.query("#tab-bar")):
            pytest.skip("the sign-in screen is up")
        top = _top(the_app)
        assert top.endswith("○ not signed in" if size[0] >= 100 else "○"), top


async def test_a_tab_is_opened_by_a_click() -> None:
    """TB8."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await pilot.click("#tab-config")
        await settle(pilot, 20)
        assert type(the_app.screen).__name__ == "ProvidersScreen", the_app.screen


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", PAGES)
async def test_tab_row_has_no_brand_or_settings(
    page: str, size: tuple[int, int]
) -> None:
    """Amendment 7: the five tabs, no "ONEX" and no Settings tab."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        top = _top(the_app)
        assert "ONEX" not in top, top
        assert "Settings" not in top, top
        names = [w.id for w in the_app.screen.query(".dp-tab")]
        assert names == [f"tab-{name.lower()}" for name in TABS], names


@pytest.mark.parametrize("size", SIZES)
async def test_tab_gaps_at_least_three(size: tuple[int, int]) -> None:
    """Amendment 7: spaced, with a cell either side of a label in its highlight."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        tabs = list(the_app.screen.query(".dp-tab"))
        for left, right in itertools.pairwise(tabs):
            gap = right.region.x - left.region.right
            assert gap >= 3, (left.id, right.id, gap)
        for tab in tabs:
            line = text_of(lines_of(the_app, tab)[0])
            assert line.startswith(" "), (tab.id, line)
            assert line.endswith(" "), (tab.id, line)
        assert tabs[-1].region.right < size[0], tabs[-1].region
        assert all(t.region.width > 0 for t in tabs)


async def test_settings_opens_from_slash_and_palette() -> None:
    """Amendment 7: /settings and the palette open it; ? names it."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        assert type(the_app.screen).__name__ == "SettingsScreen", the_app.screen
        await pilot.press("question_mark")
        await settle(pilot)
        shown = screen_text(the_app)
        assert "/settings" in shown, shown
        for _ in range(3):
            await pilot.press("escape")
            await settle(pilot)
        await pilot.press("ctrl+p")
        await settle(pilot, 10)
        for char in "/settings":
            await pilot.press("slash" if char == "/" else char)
        await settle(pilot, 15)
        await pilot.press("enter")
        await settle(pilot, 20)
        assert type(the_app.screen).__name__ == "SettingsScreen", the_app.screen


def _all_ready() -> ModelTuiSelection:
    """Every model ready: no tab needs the person."""
    return ModelTuiSelection(
        entries=(
            model_entry(QWEN, provider="local", url=LOCAL_URL),
            model_entry(GEMINI, price_in="0.08", price_out="0.30"),
        ),
        first=("local", QWEN),
        first_url=LOCAL_URL,
    )


def _one_untested() -> ModelTuiSelection:
    """One model not tested and none failing: the Model tab is amber."""
    return ModelTuiSelection(
        entries=(
            model_entry(QWEN, provider="local", url=LOCAL_URL),
            model_entry(GEMINI, status="untested", price_in="0.08", price_out="0.30"),
        ),
        first=("local", QWEN),
        first_url=LOCAL_URL,
    )


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
async def test_open_tab_is_filled_accent(theme: str, size: tuple[int, int]) -> None:
    """Amendment 8: the open tab is a solid #2563EB block with white text; the
    others are plain muted text on the terminal's own ground."""
    the_app = app(chosen=_all_ready)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        open_row = lines_of(the_app, one(the_app, "#tab-model"))[0]
        name = span_of(open_row, "Model")
        assert all(same_colour(c.bg, "#2563eb") for c in name), name
        assert all(same_colour(c.fg, "#ffffff") for c in name), name
        assert same_colour(open_row[0].bg, "#2563eb"), open_row[0]
        assert same_colour(open_row[-1].bg, "#2563eb"), open_row[-1]
        for other in ("config", "delegation", "dashboard", "docker"):
            row = lines_of(the_app, one(the_app, f"#tab-{other}"))[0]
            assert not any(same_colour(c.bg, "#2563eb") for c in row), (other, row)
            assert all_in(span_of(row, other.title()), token(theme, "muted")), other


def test_open_tab_contrast() -> None:
    """Amendment 8: white on the fill reads at least 4.5:1, in both themes."""
    for theme in THEMES:
        colours = tokens(theme)
        ratio = contrast(
            Color.parse(colours.tab_open_text).hex6.lower(),
            Color.parse(colours.tab_open).hex6.lower(),
        )
        assert ratio >= 4.5, (theme, ratio)


@pytest.mark.parametrize(
    ("chosen", "delegation", "dot"),
    [
        (_all_ready, "hook", None),
        (_one_untested, "hook", "warning"),
        (selection, "off", "error"),
    ],
)
async def test_tab_dots_only_for_attention(
    chosen: Callable[[], ModelTuiSelection], delegation: str, dot: str | None
) -> None:
    """Amendment 8: all ready shows no dot anywhere; one model not tested shows an
    amber dot on Model; one not working shows red. Delegation off and a running
    dashboard never show one."""
    the_app = app(chosen=chosen, delegation=delegation)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        for name in ("config", "delegation", "dashboard", "docker"):
            shown = text_of(lines_of(the_app, one(the_app, f"#tab-{name}"))[0])
            assert "●" not in shown, (name, shown)
            assert "○" not in shown, (name, shown)
        row = lines_of(the_app, one(the_app, "#tab-model"))[0]
        if dot is None:
            assert "●" not in text_of(row), text_of(row)
            assert "○" not in text_of(row), text_of(row)
        else:
            assert all_in(span_of(row, "●"), token("onex-dark", dot)), (dot, row)
