# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The differences from the approved D+ pictures found in review (OMN-26620).

Failure modes, one test group each:
  R1  the page title is drawn over the sidebar's logo, or has no subtitle.
  R2  the delegation state at the top right wraps, or is not a green dot line.
  R3  "not working" is not the danger colour, or "not tested" is not amber.
  R4  a sidebar icon differs from the picture.
  R5  the narrow rail breaks "ONEX" over two lines.
  (R6 to R8, the page contents, are in test_dplus_review_pages_omn26620.py.)
  R9  a hint line does not end "? more", or a button sits beside it.
  S1  a second line sits under the delegation state at the top right.
  S3  the open section's state dot loses its colour in the narrow rail, or the
      rail's icons are not one row apart.
"""

from __future__ import annotations

import pytest
from textual.widgets import Button

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION3,
    QWEN,
    SECTIONS,
    THEMES,
    app,
    command,
    model_entry,
    offline,
    one,
    panels,
    screen_lines,
    screen_text,
    selection,
    settle,
    start,
    text_in,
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

PAGES = ("config", "model", "delegation", "dashboard", "docker", "settings")
SUBTITLES = {
    "config": "providers and keys",
    "model": "which model every task tries first",
    "delegation": "let Claude Code hand tasks to your models",
    "dashboard": "usage, cost and savings",
    "docker": "optional: the full self-hosted stack",
    "settings": "account, look and notifications",
}


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("page", PAGES)
async def test_title_sits_right_of_the_sidebar(
    page: str, size: tuple[int, int]
) -> None:
    """R1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        bar = one(the_app, "#sidebar")
        title = one(the_app, "#page-title")
        assert title.region.x >= bar.region.right, (title.region, bar.region)
        assert title.region.y == 0, title.region
        shown = " ".join(text_in(the_app, title).split())
        assert shown.startswith(page.title()), shown
        if size[0] >= 100:
            assert SUBTITLES[page] in shown, shown
        top = screen_lines(the_app)[0][: bar.region.right]
        assert page.title() not in top, top


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_title_and_hint_start_beside_the_sidebar(size: tuple[int, int]) -> None:
    """R1: two cells in at full width, one in the narrow rail, as the pictures."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        edge = one(the_app, "#sidebar").region.right
        for selector in ("#page-title", "#hint"):
            widget = one(the_app, selector)
            line = lines_of(the_app, widget)[0]
            shown = text_of(line)
            at = widget.region.x + len(shown) - len(shown.lstrip())
            assert at == edge + 2, (selector, at, edge)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_state_is_one_green_line(size: tuple[int, int], theme: str) -> None:
    """R2."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        state = one(the_app, "#page-state")
        assert state.region.height == 1, state.region
        assert state.region.right >= size[0] - 2, state.region
        row = lines_of(the_app, state)[0]
        said = span_of(row, "● delegation on")
        assert all_in(said, token(theme, "success")), (text_of(row), said)


async def test_state_off_is_a_hollow_muted_dot() -> None:
    """R2: off is not drawn green."""
    the_app = app(delegation="off")
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        row = lines_of(the_app, one(the_app, "#page-state"))[0]
        said = span_of(row, "○ delegation off")
        assert all_in(said, token("onex-dark", "muted")), said


@pytest.mark.parametrize("theme", THEMES)
async def test_not_working_is_red(theme: str) -> None:
    """R3."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        rows = lines_of(the_app, one(the_app, "#nav-model"))
        said = span_of(rows[1], "1 not working")
        assert all_in(said, token(theme, "error")), said


@pytest.mark.parametrize("theme", THEMES)
async def test_not_tested_is_amber(theme: str) -> None:
    """R3: nothing failed, one model has no test."""

    def untested():
        return selection().model_copy(
            update={
                "entries": (
                    model_entry(QWEN, provider="local", url="http://127.0.0.1:8000"),
                    model_entry(AION3, status="untested"),
                )
            }
        )

    the_app = app(chosen=untested)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        rows = lines_of(the_app, one(the_app, "#nav-model"))
        said = span_of(rows[1], "1 not tested")
        assert all_in(said, token(theme, "warning")), said


async def test_sidebar_icons_match_the_picture() -> None:
    """R4."""
    wanted = dict(zip(SECTIONS, "◆◈⇄▤▦⚙", strict=True))
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        shown = {
            name: text_in(the_app, one(the_app, f"#nav-{name}")).strip()[0]
            for name in SECTIONS
        }
        assert shown == wanted, shown


async def test_narrow_rail_keeps_onex_on_one_line() -> None:
    """R5."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        bar = one(the_app, "#sidebar")
        rail = [line[: bar.region.right] for line in screen_lines(the_app)]
        assert rail[0].strip() == "ONEX", rail[:3]
        assert not any(line.strip() in ("X", "ONE") for line in rail), rail
        dotted = [
            name
            for name in SECTIONS
            if "●" in text_in(the_app, one(the_app, f"#nav-{name}"))
        ]
        assert dotted == ["model"], dotted


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("page", PAGES)
async def test_hint_ends_with_more_and_has_no_buttons(
    page: str, size: tuple[int, int]
) -> None:
    """R9."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        hint = one(the_app, "#hint")
        assert hint.region.height == 1, hint.region
        line = text_in(the_app, hint).strip()
        assert line.endswith("· ? more"), line
        buttons = [
            str(b.label)
            for b in the_app.screen.query(Button)
            if b.display and b.region.area and b.region.y >= hint.region.y - 1
        ]
        assert not buttons, buttons
        assert screen_cells(the_app)


@pytest.mark.parametrize("page", PAGES)
async def test_question_mark_lists_every_key_and_escape_closes(page: str) -> None:
    """R9: what "? more" opens."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        before = type(the_app.screen)
        await pilot.press("question_mark")
        await settle(pilot)
        assert "Keys" in panels(the_app), list(panels(the_app))
        said = screen_text(the_app)
        for words in ("palette", "back", "commands"):
            assert words in said, (words, said)
        await pilot.press("escape")
        await settle(pilot)
        assert type(the_app.screen) is before, type(the_app.screen)


@pytest.mark.parametrize("page", PAGES)
async def test_nothing_sits_under_the_delegation_state(page: str) -> None:
    """S1."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        state = one(the_app, "#page-state")
        under = screen_lines(the_app)[1][state.region.x : state.region.right]
        assert "providers" not in under, (page, under)


@pytest.mark.parametrize("theme", THEMES)
async def test_narrow_rail_dot_keeps_its_colour_when_open(theme: str) -> None:
    """S3: not working is red on the open section too."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        row = lines_of(the_app, one(the_app, "#nav-model"))[0]
        dot = span_of(row, "●")
        assert all_in(dot, token(theme, "error")), dot


async def test_narrow_rail_icons_are_one_row_apart() -> None:
    """S3."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        rows = [one(the_app, f"#nav-{name}").region.y for name in SECTIONS]
        assert rows == [3, 5, 7, 9, 11, 13], rows
