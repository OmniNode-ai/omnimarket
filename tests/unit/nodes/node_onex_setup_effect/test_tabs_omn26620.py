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
"""

from __future__ import annotations

import itertools

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    lines_of,
    span_of,
    text_of,
    token,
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
    """TB3: the sample data has a model that is not working; delegation is on."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        for tab, role in (("model", "error"), ("delegation", "success")):
            row = lines_of(the_app, one(the_app, f"#tab-{tab}"))[0]
            assert f"{tab.title()} ●" in text_of(row), text_of(row)
            dot = span_of(row, "●")
            assert all_in(dot, token(theme, role)), (tab, dot)


@pytest.mark.parametrize("size", SIZES)
async def test_delegation_off_is_a_hollow_dot(size: tuple[int, int]) -> None:
    """TB7."""
    the_app = app(delegation="off")
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        row = lines_of(the_app, one(the_app, "#tab-delegation"))[0]
        assert "Delegation ○" in text_of(row), text_of(row)
        assert all_in(span_of(row, "○"), token("onex-dark", "muted"))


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
