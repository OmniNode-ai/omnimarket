# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 37 (AC149): the Dashboard at 80x24 has no
clipped frame and no stray scrollbar; the local dashboard is one line.

Failure modes:
  B37a  the "Last 7 days" panel has no bottom border at 80x24.
  B37b  a scrollbar is drawn outside the panel's frame.
  B37c  the Cloud panel takes 20 columns and 3 empty rows for "coming soon".
  B37d  a taller window loses its panels (the compact line leaks upward).
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    panels,
    screen_lines,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_BARS = set("▁▂▃▄▅▆▇█▔▀")


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_dashboard_at_80x24_is_whole(theme: str) -> None:
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "dashboard")
        lines = screen_lines(the_app)
        hint_y = one(the_app, "#hint").region.y
        shown = panels(the_app)
        week = shown.get(words["dash_week"])
        assert week is not None, list(shown)
        region = week.region
        # B37a: both corners of the frame, top and bottom, are on the screen.
        assert region.bottom <= hint_y - 1, (region, hint_y)
        assert lines[region.y][region.x] == "╭", lines[region.y]
        assert lines[region.bottom - 1][region.x] == "╰", lines[region.bottom - 1]
        assert lines[region.bottom - 1][region.right - 1] == "╯", lines[
            region.bottom - 1
        ]
        # B37b: nothing drawn right of the frame.
        right = [lines[y][region.right :] for y in range(region.y, region.bottom)]
        assert not any(set(cell) & _BARS for cell in right), right
        # No frame below it is cut by the key line: the next panel starts
        # out of sight, under pgdn.
        cut = [
            y
            for y in range(region.bottom, hint_y)
            if lines[y].strip()[:1] in ("╭", "│")
        ]
        assert not cut, [lines[y] for y in cut]
        # B37c: one line for the local dashboard and Cloud, no Cloud panel.
        assert words["dash_cloud"] not in shown, list(shown)
        line = next(ln for ln in lines if words["dash_local"] in ln)
        assert "● Running" in line, line
        assert words["dash_cloud_line"] in line, line


async def test_dashboard_keeps_its_panels_when_tall() -> None:
    """B37d."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        shown = panels(the_app)
        assert words["dash_local"] in shown, list(shown)
        assert words["dash_cloud"] in shown, list(shown)
