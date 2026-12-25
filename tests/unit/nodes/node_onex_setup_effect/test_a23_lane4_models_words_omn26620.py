# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 items 27 and 28 (AC139, AC140): the Models words.

Order, verified in code before the words were chosen: the pick is 1, then
delegation's own order (``selected_model_routes``: Local Models by URL, then each
key's models in registration order, then named connections), a model not working
is skipped, and Claude Code does the task when none can.

Failure modes this catches: "2 and 3 are delegation's own order" says whose
order it is but not what happens when 1 fails; "Last test  Not measured" uses
the money word for a test that has no record.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from tests.unit.nodes.node_onex_setup_effect import dplus_support as d

pytestmark = pytest.mark.unit

THREE = "1 is your pick. If it fails, 2 is tried, then 3, then Claude Code."


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_the_order_line_says_what_is_tried_after_1(
    size: tuple[int, int],
) -> None:
    the_app = d.app()
    async with the_app.run_test(size=size) as pilot:
        await d.start(pilot)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): /model opens the Models page; /models is no longer a command.
        await d.command(pilot, "model")
        shown = d.screen_text(the_app)
    assert THREE in shown, shown
    assert "delegation's own order" not in shown, shown


def test_each_count_says_the_same_way() -> None:
    assert say("model_line_pick") == (
        "1 is your pick. If it fails, Claude Code does the task."
    )
    assert say("model_line_pick_two") == (
        "1 is your pick. If it fails, 2 is tried, then Claude Code."
    )
    assert say("model_line_pick_three") == THREE
    assert say("model_line_pick_more", last=5) == (
        "1 is your pick. If it fails, 2 to 5 are tried in turn, then Claude Code."
    )


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_a_test_with_no_record_says_not_recorded(size: tuple[int, int]) -> None:
    the_app = d.app()
    async with the_app.run_test(size=size) as pilot:
        await d.start(pilot)
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): /model opens the Models page; /models is no longer a command.
        await d.command(pilot, "model")
        if size == (80, 24):
            # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): at 80x24 the
            # Details start a whole window below (f4, item 2); pgdn shows them.
            await pilot.press("pagedown")
            await d.settle(pilot, 10)
        shown = d.screen_text(the_app)
    row = next(line for line in shown.splitlines() if "Last test" in line)
    assert "not recorded" in row, row
    assert "Not measured" not in shown, shown
