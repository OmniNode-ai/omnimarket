# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC34 (OMN-26620): the / menu is one floating rounded panel (D+ page 08)."""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    THEMES,
    app,
    offline,
    screen_lines,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
async def test_menu_is_one_rounded_panel(size: tuple[int, int], theme: str) -> None:
    """One top edge with the title, one bottom edge, sides on every row between."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await pilot.press("slash")
        await settle(pilot)
        lines = screen_lines(the_app)
        top = next(
            i for i, line in enumerate(lines) if "╭" in line and "Commands" in line
        )
        left, right = lines[top].index("╭"), lines[top].rindex("╮")
        bottom = next(i for i in range(top + 1, len(lines)) if lines[i][left] == "╰")
        assert lines[bottom][right] == "╯", lines[bottom]
        inside = lines[top + 1 : bottom]
        assert any("/config" in line for line in inside), inside
        for line in inside:
            assert line[left] == "│", line
            assert line[right] == "│", line
            assert "╭" not in line[left + 1 : right], line
