# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tabs across the top on every page, no sidebar (OMN-26620).

Operator 2026-12-04, three times: tabs on top, not at the side. Then, on the
filled blue block: "very bad design and tab doesn't look like tab", and "remove
dot from model tab it's bad" (amendment 10). Then, with a picture of five
boxed tabs: "i want this" (amendments 11 and 12).

Failure modes:
  TB1  a page still has a sidebar, or no tab row.
  TB2  the tab row loses a tab name or the account, or does not fit 80 columns.
  TB3  a tab carries a dot or circle, of any colour (amendment 10: none).
  TB4  title, panels or hint line do not use the width the rail gave up.
  TB5  the title sits against the tab row, with no blank line.
  TB6  a two-panel page leaves one column stopping short of the other.
  TB7  signed out is not said.
  TB8  a click on a tab does not open it.
  TB9  a tab is not its own rounded box, or the boxes touch (amendment 11).
  TB10 the open tab is not blue on its fill, or its name reads under 4.5:1
       (amendment 12); another tab is not a grey box with a muted name.
  TB11 the Model tab does not say "Models".
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from rich.cells import cell_len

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
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

# AC67 renamed the first tab from Config to Providers.
TABS = ("Providers", "Models", "Delegation", "Dashboard", "Docker")
# Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): each tab's icon, left of its name.
TAB_ICONS = {
    "config": "≡",
    "model": "⬡",
    "delegation": "━●",
    "dashboard": "▦",
    "docker": "◫",
}
#: Spaces inside a tab each side, set by the test that draws them.
_PAD = [1]
#: Settings is a page with the row, and no tab of its own.
PAGES = ("config", "model", "delegation", "dashboard", "docker", "settings")
SIZES = [(140, 40), (80, 24)]
THEMES = ("onex-dark", "onex-light")
SUBTITLES = {
    "config": "keys, and the models they give",
    "model": "the order tasks try",  # AC73
    "delegation": "let Claude Code hand tasks to your models",
    "dashboard": "what delegation saved you",  # AC77 page head.
    # AC78 describes the optional stack in the page heading.
    "docker": "optional: run the whole stack on this computer",
    "settings": "account, look and notifications",
}
#: The tab row's three lines: the boxes' tops, the names, the boxes' bottoms.
BOX_TOP, NAMES, UNDER = 0, 1, 2


def _names(the_app) -> str:
    return screen_lines(the_app)[NAMES].rstrip()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", PAGES)
async def test_every_page_has_the_tab_row(page: str, size: tuple[int, int]) -> None:
    """TB1, TB2, TB5."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        assert not list(the_app.screen.query("#sidebar"))
        top = _names(the_app)
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): each tab name follows its icon.
        # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): the icon sits in a two-cell field, one space follows it.
        assert top.lstrip(" \u2502").startswith("\u2261  Providers"), top
        at = [top.index(name) for name in TABS]
        assert at == sorted(at), top
        # AC67: "Providers" is three cells wider than "Config", so at 80 columns
        # the account is the first name.
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): with the tab icons, at 80 columns the account gives way to its dot.
        # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): with no padding inside a tab at 80 columns, the account keeps its first name.
        account = "● Sample" if size[0] == 80 else "● Sample Person"
        assert top.endswith(account), top
        assert len(top) <= size[0] - 1, top
        lines = screen_lines(the_app)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
        # the blank row between the tabs and the title goes.
        at = 4 if size[1] >= 30 else 3
        if at == 4:
            assert not lines[3].strip(), lines[3]
        # AC67: the Config page is titled Providers.
        title = "Providers" if page == "config" else page.title()
        assert lines[at].strip().startswith(title), lines[at]
        if size[0] >= 100:
            assert SUBTITLES[page] in lines[4], lines[4]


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
            # The title shares its top rows with the tab row: its own line is the last.
            shown = [part for part in line if part.strip()][-1]
            widget = one(the_app, selector).region
            assert widget.x + len(shown) - len(shown.lstrip()) <= 2, (selector, shown)
        edges = [
            panel.region
            for panel in the_app.screen.query(".dp-panel")
            if panel.display and panel.region.area
        ]
        if edges:
            assert min(r.x for r in edges) <= 1, edges
            # AC77 preserves every model row with a scrollable Dashboard body.
            scrollbar = (
                one(the_app, "#board").scrollbar_size_vertical
                if page == "dashboard"
                else 0
            )
            assert max(r.right for r in edges) + scrollbar == size[0], edges


@pytest.mark.parametrize(
    ("page", "left", "right"),
    [
        ("config", "#providers-panel", "#details-panel"),
        ("model", "#models-panel", "#model-details"),
        # AC76 pairs Claude Code and Today above a full-width history.
        ("delegation", "#claude-panel", "#today-panel"),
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
        hint = one(the_app, "#hint").region
        recent = one(the_app, "#recent-panel").region if page == "delegation" else a
    assert a.bottom == b.bottom, (a, b)
    if page == "delegation":  # its history still takes the rest of the window
        assert recent.bottom >= 40 - 2, recent
    else:
        # TB6 amended 2026-12-05 ("fit, pairs end together"): the pair ends
        # where the taller panel's words end, above the key line.
        assert a.bottom <= hint.y, (a, hint)


def _one_untested() -> ModelTuiSelection:
    """One model not tested and none failing."""
    return ModelTuiSelection(
        entries=(
            model_entry(QWEN, provider="local", url=LOCAL_URL),
            model_entry(GEMINI, status="untested", price_in="0.08", price_out="0.30"),
        ),
        first=("local", QWEN),
        first_url=LOCAL_URL,
    )


@pytest.mark.parametrize(
    ("chosen", "delegation"),
    [(_one_untested, "hook"), (selection, "hook"), (selection, "off")],
)
async def test_no_tab_has_a_dot(
    chosen: Callable[[], ModelTuiSelection], delegation: str
) -> None:
    """TB3, amendment 10: a model not tested, one not working, delegation off:
    no tab shows a dot or a circle."""
    the_app = app(chosen=chosen, delegation=delegation)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        for name in PAGES[:-1]:
            for row in lines_of(the_app, one(the_app, f"#tab-{name}")):
                # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the Delegation tab's toggle icon is not a state dot.
                shown = text_of(row).replace("\u2501\u25cf", "")
                assert "●" not in shown, (name, shown)
                assert "○" not in shown, (name, shown)


@pytest.mark.parametrize("size", SIZES)
async def test_signed_out_is_said(size: tuple[int, int]) -> None:
    """TB7."""
    the_app = app(signed_in=False)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        if not list(the_app.screen.query("#tab-bar")):
            pytest.skip("the sign-in screen is up")
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): with the tab icons, at 80 columns the account gives way to its dot.
        said = "○" if size[0] == 80 else "○ not signed in"
        assert _names(the_app).endswith(said), _names(the_app)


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
        top = _names(the_app)
        assert "ONEX" not in top, top
        assert "Settings" not in top, top
        names = [w.id for w in the_app.screen.query(".dp-tab")]
        assert names == [f"tab-{page}" for page in PAGES[:-1]], names


# Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): a tab holds its icon and name, with two spaces inside where the row has room.
def _box(rows: list, word: str) -> tuple[str, str, str]:
    """A tab's three lines, without the gap after the box."""
    width = len(word) + 2 + 2 * _PAD[0]
    texts = [text_of(row) for row in rows]
    start = len(texts[1]) - len(texts[1].lstrip())
    return tuple(t[start : start + width] for t in texts)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("page", ["config", "model", "docker"])
async def test_every_tab_is_a_rounded_box(page: str, size: tuple[int, int]) -> None:
    """TB9: each tab is ╭─╮ │ name │ ╰─╯, with a gap before the next box."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): at 80 columns the padding inside a tab goes before the icon field or the account's dot does.
        _PAD[0] = 2 if size[0] >= 140 else 0
        pad = " " * _PAD[0]
        for key, word in zip(PAGES[:-1], TABS, strict=True):
            # Amended 2026-12-06 (OMN-26620, operator screenshot: W7): the icon sits in a two-cell field, one space follows it.
            icon = TAB_ICONS[key]
            word = f"{icon}{' ' * (2 - cell_len(icon))} {word}"
            rows = lines_of(the_app, one(the_app, f"#tab-{key}"))
            top, middle, under = _box(rows, word)
            dash = "\u2500" * (len(word) + 2 * len(pad))
            assert top == f"\u256d{dash}\u256e", (key, top)
            assert middle == f"\u2502{pad}{word}{pad}\u2502", (key, middle)
            assert under == f"\u2570{dash}\u256f", (key, under)
        line = _names(the_app)
        assert "\u2502\u2502" not in line, line
        assert line.count("\u2502 \u2502") == len(TABS) - 1, line
        _PAD[0] = 1


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", SIZES)
async def test_open_tab_is_blue_on_its_fill(theme: str, size: tuple[int, int]) -> None:
    """TB10: the open box and its name in primary, the name on the tab's own
    fill, and that reads at least 4.5:1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        rows = lines_of(the_app, one(the_app, "#tab-model"))
        primary, fill = token(theme, "primary"), token(theme, "tab_open_fill")
        for row in rows:
            edge = [
                cell for cell in row if cell.char in "\u256d\u256e\u2570\u256f\u2502"
            ]
            assert edge, row
            assert all_in(edge, primary), (theme, edge)
        name = span_of(rows[1], "Models")
        assert all_in(name, primary), name
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): E7: the open tab is its accent border and bold accent name, with no fill.
        assert not any(same_colour(cell.bg, fill) for cell in name), name
        ground = token(theme, "background")
        assert contrast(primary, ground) >= 4.5, (theme, contrast(primary, ground))


@pytest.mark.parametrize("theme", THEMES)
async def test_other_tabs_are_grey_boxes(theme: str) -> None:
    """TB10: a tab you are not on is a box in the border colour, its name
    muted, with no fill."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        fill = token(theme, "tab_open_fill")
        for key, word in (
            ("config", "Providers"),
            ("delegation", "Delegation"),
            ("docker", "Docker"),
        ):
            rows = lines_of(the_app, one(the_app, f"#tab-{key}"))
            edge = [
                cell
                for row in rows
                for cell in row
                if cell.char in "\u256d\u256e\u2570\u256f\u2502\u2500"
            ]
            assert all_in(edge, token(theme, "border")), (key, edge)
            name = span_of(rows[1], word)
            assert all_in(name, token(theme, "muted")), key
            assert not any(same_colour(cell.bg, fill) for cell in name), key


async def test_tab_says_models() -> None:
    """TB11: the tab and the page title say "Models"."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the tab shows its icon and two spaces inside at 140 columns.
        assert "\u2502  \u2b21  Models  \u2502" in _names(the_app), _names(the_app)
        assert screen_lines(the_app)[4].strip().startswith("Models"), screen_lines(
            the_app
        )[4]


@pytest.mark.parametrize("page", PAGES)
async def test_tab_row_fits_80(page: str) -> None:
    """TB2: at 80x24 every name, the box and the account fit on the row."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, page)
        lines = screen_lines(the_app)
        for row in (BOX_TOP, NAMES, UNDER):
            assert len(lines[row].rstrip()) <= 80, lines[row]
        assert all(name in lines[NAMES] for name in TABS), lines[NAMES]
        assert "●" in lines[NAMES], lines[NAMES]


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
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): /settings is
        # a command, not a key; the keys window opened here is "Keys ·
        # Settings" and starts with this page's keys.
        assert "/settings" not in shown, shown
        assert "Keys · Settings" in shown, shown
        for _ in range(3):
            await pilot.press("escape")
            await settle(pilot)
        await pilot.press("ctrl+p")
        await settle(pilot, 10)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 34): ctrl+p opens
        # the / menu with its "/" already typed.
        for char in "settings":
            await pilot.press("slash" if char == "/" else char)
        await settle(pilot, 15)
        await pilot.press("enter")
        await settle(pilot, 20)
        assert type(the_app.screen).__name__ == "SettingsScreen", the_app.screen
