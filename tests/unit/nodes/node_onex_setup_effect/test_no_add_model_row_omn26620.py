# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models has no "+ Add a model" row (OMN-26620 amendment 14).

The operator 2026-12-04, on a picture of the row: "remove".

Failure modes:
  M1  the row, or "keys live in Config", is still drawn.
  M2  `a` or `+` still leaves Models for Config.
  M3  the panel keeps an empty row where the add row was.
"""

from __future__ import annotations

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_no_add_model_row(size: tuple[int, int]) -> None:
    """M1, M3: no add row and nothing where it was."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 12)
        shown = screen_text(the_app)
        assert "Add a model" not in shown
        assert "keys live in Config" not in shown
        assert not the_app.screen.query("#add-row")
        assert not the_app.screen.query("#add-model")


@pytest.mark.parametrize("key", ["a", "plus"])
async def test_a_and_plus_do_nothing_on_models(key: str) -> None:
    """M2: both keys leave Models open."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 12)
        the_app.screen.query_one("#models").focus()
        await pilot.press(key)
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == "ModelPickScreen", the_app.screen
