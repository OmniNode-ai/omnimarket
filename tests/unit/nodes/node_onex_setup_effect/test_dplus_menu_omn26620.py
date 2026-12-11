# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The / list sits open under the prompt (OMN-26620).

Operator 2026-12-04: "remove commands name and box make it open". This replaces
AC34's one rounded panel titled Commands.

Failure modes:
  OL1  the list still draws a "Commands" title or a box.
  OL2  its rows do not start where the prompt's text does.
  OL3  the count of the rest is lost.
"""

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

BOX = set("│╭╮╰╯┌┐└┘┃")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
async def test_the_command_list_is_open(size: tuple[int, int], theme: str) -> None:
    """OL1, OL2, OL3."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await pilot.press("slash")
        await settle(pilot)
        menu = the_app.query_one("#palette")
        more = the_app.query_one("#palette-more")
        lines = screen_lines(the_app)[menu.region.y : more.region.bottom]
        assert "Commands" not in "\n".join(lines), lines[0]
        assert not (BOX & set("".join(lines))), lines
        prompt = the_app.query_one("#prompt")
        first = lines[0].replace("\u258c", " ")  # AC25 amended 2026-12-05: the bar
        assert len(first) - len(first.lstrip()) == prompt.region.x, (first, prompt)
        assert lines[-1].strip().startswith("↓ "), lines[-1]
        assert lines[-1].strip().endswith("more"), lines[-1]
