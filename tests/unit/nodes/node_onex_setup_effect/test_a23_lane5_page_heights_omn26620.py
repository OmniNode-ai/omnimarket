# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 40 (AC152): every page's panels reach the row
above the key line; below 30 rows the blank rows around the title go.

Failure modes:
  H40a  Providers, Models and the lists stop short (Models at 200x50 ends on
        row 19, rows 20-48 empty).
  H40b  at 80x24 the tabs, a blank row, the title and a blank row take 6 of
        the 24 rows.
  H40c  a taller window loses the blank rows around the title too.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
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


def _lowest(the_app: OnexTui) -> int:
    """The row under the lowest panel frame on the page."""
    screen = the_app.screen
    shown = [
        w
        for w in screen.query(".dp-panel, #tlist, #tpreview")
        if w.display and w.region.area and w.region.y > 3
    ]
    assert shown, type(screen).__name__
    return max(w.region.bottom for w in shown)


@pytest.mark.parametrize("size", [(80, 24), (120, 34), (200, 50)])
@pytest.mark.parametrize("page", PAGES)
async def test_panels_reach_the_row_above_the_key_line(
    page: str, size: tuple[int, int]
) -> None:
    """H40a."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        lines = screen_lines(the_app)
        hint_y = one(the_app, "#hint").region.y
        # Amended 2026-12-06 (OMN-26620, screen review R1-13): a page that holds no
        # rows fits its panels to their content (AC205, AC206: these two as well).
        no_rows = ("docker", "settings", "delegation", "dashboard")
        assert page in no_rows or _lowest(the_app) >= hint_y - 1, (
            page,
            _lowest(the_app),
            hint_y,
            "\n".join(lines),
        )
        assert not lines[hint_y - 1].strip(), (page, lines[hint_y - 1])


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
@pytest.mark.parametrize("page", PAGES)
async def test_short_window_drops_the_blank_rows_around_the_title(
    page: str, theme: str
) -> None:
    """H40b: at 80x24 the title is on row 3 and the page starts on row 4."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, page)
        lines = screen_lines(the_app)
        title = one(the_app, "#page-title")
        assert title.region.bottom == 4, (page, title.region)
        assert lines[3].strip(), (page, lines[3])
        assert lines[4].strip(), (page, "\n".join(lines[:8]))


@pytest.mark.parametrize("page", ["model", "settings"])
async def test_tall_window_keeps_the_blank_rows(page: str) -> None:
    """H40c."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, page)
        lines = screen_lines(the_app)
        assert not lines[3].strip(), lines[:7]
        assert lines[4].strip(), lines[:7]
        assert not lines[5].strip(), lines[:7]
