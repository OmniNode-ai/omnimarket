# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 36 (AC148): Models at 80x24 shows a one-line
summary of the selected model and says "pgdn details".

Failure modes:
  M36a  the Details panel is a title border with nothing under it.
  M36b  the Details are reachable only by a pgdn no line mentions.
  M36c  the summary is missing or names another model than the cursor's.
  M36d  a window with room for the Details shows the summary as well.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION3,
    QWEN,
    app,
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _summary(lines: list[str], name: str) -> str | None:
    words = tui_design().words
    for line in lines:
        if name in line and words["model_details_more"] in line:
            return line
    return None


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_models_at_80x24_has_a_summary_and_says_pgdn(theme: str) -> None:
    """M36a, M36b, M36c."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        lines = screen_lines(the_app)
        hint_y = one(the_app, "#hint").region.y
        line = _summary(lines[:hint_y], QWEN)
        assert line is not None, "\n".join(lines)
        for part in (words["model_row_ready"], words["model_your_pick"], "131k"):
            assert part in line, line
        # No frame cut to a bare title row just above the key line.
        assert not any(
            lines[y].lstrip().startswith("╭") and not lines[y + 1].strip()
            for y in range(6, hint_y - 1)
        ), "\n".join(lines)
        assert words["model_details_more"] in lines[hint_y], lines[hint_y]
        # M36c: the summary follows the cursor.
        await pilot.press("down")
        await settle(pilot)
        lines = screen_lines(the_app)
        assert _summary(lines[:hint_y], AION3) is not None, "\n".join(lines)
        # pgdn shows the Details, whole.
        await pilot.press("pagedown")
        await settle(pilot)
        details = one(the_app, "#model-details").region
        assert details.bottom <= hint_y, (details, hint_y)


@pytest.mark.parametrize("size", [(120, 34), (200, 50)])
async def test_roomy_models_page_has_no_summary(size: tuple[int, int]) -> None:
    """M36d."""
    words = tui_design().words
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        lines = screen_lines(the_app)
        assert _summary(lines, QWEN) is None, "\n".join(lines)
        assert words["model_details_more"] not in lines[one(the_app, "#hint").region.y]
