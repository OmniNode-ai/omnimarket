# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The differences from picture 05 found in review 4 (OMN-26620).

Failure modes, one test group each:
  D1  a page's body stops one column short of the right edge.
  D2  the week's figures sit right under the title, or not indented as drawn.
  D3  the task count and the amount spent are not bold.
  D4  at full size the keys follow the address with one blank row, not two.
  (D5, lines across the bars, is checked in a real terminal.)
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from textual.widget import Widget

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WIDE, NARROW = (140, 40), (80, 24)
#: Each page and the widget that holds its body.
BODIES = {
    "config": "#form",
    "model": "#pick",
    "delegation": "#deleg",
    "dashboard": "#board",
    "docker": "#dockerbox",
    "settings": "#sboard",
}


@pytest.mark.parametrize("size", [WIDE, NARROW])
@pytest.mark.parametrize("page", BODIES)
async def test_every_page_body_reaches_the_right_edge(
    page: str, size: tuple[int, int]
) -> None:
    """D1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        body = one(the_app, BODIES[page])
        assert body.content_region.right == size[0], (page, body.content_region)


def _find(the_app: Any, words: str) -> tuple[int, int]:
    """Where ``words`` are first drawn: column, row."""
    for row, line in enumerate(screen_lines(the_app)):
        if words in line:
            return line.index(words), row
    raise AssertionError(f"{words!r} is not drawn")


# 2026-12-05: from 40 rows the week's figures are tiles (test_tui_six_1205 S4);
# these check the words beside the chart, just under that.
@pytest.mark.parametrize("size", [(WIDE[0], 39), NARROW])
async def test_week_figures_sit_as_drawn(size: tuple[int, int]) -> None:
    """D2: rows below the panel's title, and past the Local panel's text."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        title_row = _find(the_app, "Last 7 days")[1]
        column, row = _find(the_app, "$4.12 saved")
        left = one(the_app, "#bstate").region.x
        # AC79 aligns both panels and leaves one inner row before the figures.
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 37): below 30 rows
        # the Local line has no frame, so the figures sit past its text by the
        # 7-day panel's border and inset.
        assert (row - title_row, column - left) == (2, 0 if size[1] >= 30 else 3)
        # The chart still fills the panel beside them.
        chart = one(the_app, "#week-chart")
        assert chart.region.height == cast(Widget, chart.parent).region.height


@pytest.mark.parametrize("size", [(WIDE[0], 39), NARROW])  # see D2: under the tiles
async def test_week_numbers_are_bold(size: tuple[int, int]) -> None:
    """D3: the number, not the words after it."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        strips = the_app.screen._compositor.render_strips()
        for words, number in (("42 tasks", "42"), ("$0.42 spent", "$0.42")):
            column, row = _find(the_app, words)
            weights = [
                bool(segment.style and segment.style.bold)
                for segment in strips[row]
                for _ in segment.text
            ]
            drawn = weights[column : column + len(words)]
            assert all(drawn[: len(number)]), (words, drawn)
            assert not any(drawn[len(number) + 1 :]), (words, drawn)


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_keys_sit_below_the_address_as_drawn(size: tuple[int, int]) -> None:
    """D4: and the panel keeps its height."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        address = _find(the_app, "http://127.0.0.1:8765")[1]
        keys = _find(the_app, "enter open in browser")[1]
        if size[1] < 30:
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 37): below 30
            # rows Local is one line; its keys are on the key line only.
            assert keys == size[1] - 1
            assert one(the_app, "#local-panel").region.height == 1
            return
        # AC77 puts the keys directly under the status and address.
        assert keys - address == 1
        assert one(the_app, "#local-panel").region.height == 6
