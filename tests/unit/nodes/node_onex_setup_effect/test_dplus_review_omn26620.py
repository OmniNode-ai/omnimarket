# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The differences from the approved D+ pictures found in review (OMN-26620).

Failure modes, one test group each:
  R3  "not working" is not the danger colour, or "not tested" is not amber.
  (R6 to R8, the page contents, are in test_dplus_review_pages_omn26620.py.)
  R9  a hint line does not end "esc back · ? keys", or a button sits beside it.
  S3  the open tab's state dot loses its colour in a narrow window.
The sidebar's own findings (R1, R2, R4, R5, S1) went with the sidebar; the tab
row is in test_tabs_omn26620.py.
"""

from __future__ import annotations

import pytest
from textual.widgets import Button

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    panels,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    screen_cells,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

PAGES = ("config", "model", "delegation", "dashboard", "docker", "settings")


# R3's red and amber tab dots were removed by amendment 10: no tab carries a
# dot; test_tabs_omn26620.test_no_tab_has_a_dot proves it.


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("page", PAGES)
async def test_hint_ends_with_keys_and_has_no_buttons(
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
        # amendment 16 AC63: every hint ends the same way.
        assert line.endswith("esc back · ? keys"), line
        buttons = [
            str(b.label)
            for b in the_app.screen.query(Button)
            if b.display and b.region.area and b.region.y >= hint.region.y - 1
        ]
        assert not buttons, buttons
        assert screen_cells(the_app)


@pytest.mark.parametrize("page", PAGES)
async def test_question_mark_lists_every_key_and_escape_closes(page: str) -> None:
    """R9: what "? keys" opens."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        before = type(the_app.screen)
        await pilot.press("question_mark")
        await settle(pilot)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, items 34 and 35): the
        # window is "Keys · <page>", and ctrl+p opens the / menu (no palette).
        assert any(name.startswith("Keys · ") for name in panels(the_app)), list(
            panels(the_app)
        )
        said = screen_text(the_app)
        for words in ("/ menu", "back", "commands", "This page"):
            assert words in said, (words, said)
        await pilot.press("escape")
        await settle(pilot)
        assert type(the_app.screen) is before, type(the_app.screen)


# S3 (a dot keeps its colour on the open tab) went with amendment 10's no-dot rule.
