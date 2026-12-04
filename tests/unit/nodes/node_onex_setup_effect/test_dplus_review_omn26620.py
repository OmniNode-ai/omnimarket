# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The differences from the approved D+ pictures found in review (OMN-26620).

Failure modes, one test group each:
  R3  "not working" is not the danger colour, or "not tested" is not amber.
  (R6 to R8, the page contents, are in test_dplus_review_pages_omn26620.py.)
  R9  a hint line does not end "? more", or a button sits beside it.
  S3  the open tab's state dot loses its colour in a narrow window.
The sidebar's own findings (R1, R2, R4, R5, S1) went with the sidebar; the tab
row is in test_tabs_omn26620.py.
"""

from __future__ import annotations

import pytest
from textual.widgets import Button

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION3,
    QWEN,
    THEMES,
    app,
    command,
    model_entry,
    offline,
    one,
    panels,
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
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

PAGES = ("config", "model", "delegation", "dashboard", "docker", "settings")


@pytest.mark.parametrize("theme", THEMES)
async def test_not_working_is_red(theme: str) -> None:
    """R3."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        rows = lines_of(the_app, one(the_app, "#tab-model"))
        said = span_of(rows[0], "●")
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
        rows = lines_of(the_app, one(the_app, "#tab-model"))
        said = span_of(rows[0], "●")
        assert all_in(said, token(theme, "warning")), said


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


@pytest.mark.parametrize("theme", THEMES)
async def test_narrow_tab_dot_keeps_its_colour_when_open(theme: str) -> None:
    """S3: not working is red on the open tab too."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        row = lines_of(the_app, one(the_app, "#tab-model"))[0]
        dot = span_of(row, "●")
        assert all_in(dot, token(theme, "error")), dot
