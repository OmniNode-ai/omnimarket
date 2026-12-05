# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Paging Recent tasks when it has no rows or no height (OMN-26620).

Failure modes this suite is written against (enumerated before the code):
  P1  Page Down or Page Up on a list of no height closes the app (KeyError):
      short and wide, or behind the "make the window bigger" notice.
  P2  the same on a list with no rows.
"""

from __future__ import annotations

import pytest
from textual.widgets import OptionList

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    settle,
    start,
    usage,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(80, 20), (80, 22), (80, 24), (120, 24)])
async def test_paging_recent_tasks_never_closes_the_app(size: tuple[int, int]) -> None:
    """P1: opened at the size, so the list may never have had a height."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        rows = the_app.screen.query_one("#recent", OptionList)
        rows.focus()
        await settle(pilot)
        assert the_app.focused is rows
        await pilot.press("down", "pagedown", "pageup", "pagedown")
        await settle(pilot)
        assert the_app.is_running


async def test_paging_an_empty_list_never_closes_the_app() -> None:
    """P2."""
    the_app = app(reading=lambda: usage().model_copy(update={"recent": ()}))
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        rows = the_app.screen.query_one("#recent", OptionList)
        rows.display = True
        rows.focus()
        await settle(pilot)
        await pilot.press("pagedown", "pageup")
        await settle(pilot)
        assert the_app.is_running
