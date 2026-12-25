# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 37 (AC149): the Dashboard at 80x24 has no
clipped frame and no stray scrollbar (AC206: its two panels, one under the other).

Failure modes:
  B37a  a panel has no bottom border at 80x24.
  B37b  a scrollbar is drawn outside a panel's frame.
  B37d  a taller window loses its panels.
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
        assert set(shown) == {words["dash_local"], words["dash_cloud"]}, list(shown)
        for name, panel in shown.items():
            region = panel.region
            # B37a: all four corners of the frame are on the screen.
            assert region.bottom <= hint_y - 1, (name, region, hint_y)
            top, bottom = lines[region.y], lines[region.bottom - 1]
            assert (top[region.x], top[region.right - 1]) == ("╭", "╮"), top
            assert (bottom[region.x], bottom[region.right - 1]) == ("╰", "╯"), bottom
            # B37b: nothing drawn right of the frame.
            right = [lines[y][region.right :] for y in range(region.y, region.bottom)]
            assert not any(set(cell) & _BARS for cell in right), right
        assert "● Running" in "\n".join(lines), lines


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
