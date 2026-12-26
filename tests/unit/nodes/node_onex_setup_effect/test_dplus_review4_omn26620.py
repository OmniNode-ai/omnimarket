# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The differences from picture 05 found in review 4 (OMN-26620).

Failure modes, one test group each:
  D1  a page's body stops one column short of the right edge.
  D4  at full size the keys follow the address with one blank row, not two.
"""

from __future__ import annotations

from typing import Any

import pytest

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


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_keys_sit_below_the_address_as_drawn(size: tuple[int, int]) -> None:
    """D4: and the panel keeps its height."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        address = _find(the_app, "http://127.0.0.1:8765")[1]
        keys = _find(the_app, "enter open in browser")[1]
        # AC77 puts the keys directly under the status and address.
        assert keys - address == 1
        assert one(the_app, "#local-panel").region.height == 6
