# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No "+ Add a provider" row, and a digit in the prompt is text (OMN-26620 amendment 13).

The operator 2026-12-04, on the "+ Add a provider" row: "remove". Then: "in input
area why when i type 2 config opened?"

Failure modes:
  A1  the row, or its blank line, is still drawn under Available to add.
  A2  `a` still does something on Config, or the hint still offers it.
  A3  a provider under Available to add can no longer be chosen.
  A4  a digit typed on an empty prompt opens a page instead of being typed.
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
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_no_add_provider_row(size: tuple[int, int]) -> None:
    """A1, A3: the panel ends at the last provider not added."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        assert "Add a provider" not in screen_text(the_app)
        rows = the_app.screen.query_one("#providers")
        keys = [str(key.value) for key in rows.rows]
        # The panel scrolls at 80x24: the list's own last row, not the screen's.
        assert not keys[-1].startswith("_"), keys[-3:]
        assert keys[-1] not in the_app.screen._set_up(), keys[-3:]
        assert not any(key.startswith("_add") for key in keys), keys


async def test_no_a_binding_on_config() -> None:
    """A2: `a` changes nothing on Config, and the hint does not offer it."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        before = type(the_app.screen).__name__
        await pilot.press("a")
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == before, the_app.screen
        # A letter like any other: it searches the list.
        assert the_app.screen.query_one("#provider-search").value == "a"
        hint = text_in(the_app, the_app.screen.query_one("#hint"))
        assert "add provider" not in hint, hint
        assert all(
            b.key != "a" for b in the_app.screen.BINDINGS if hasattr(b, "key")
        ), [b.key for b in the_app.screen.BINDINGS if hasattr(b, "key")]


@pytest.mark.parametrize("digit", ["1", "2", "3", "4"])
async def test_digit_on_empty_prompt_is_text(digit: str) -> None:
    """A4: with the Setup Guide showing, "<digit> bugs" is typed, not a page."""
    the_app = app()
    async with the_app.run_test(size=(140, 46)) as pilot:
        await start(pilot)
        main = the_app.screen
        assert main.query_one("#guide-wrap").display, "the guide should show at 140x46"
        for key in f"{digit} bugs":
            await pilot.press("space" if key == " " else key)
        await settle(pilot, 12)
        assert the_app.screen is main, the_app.screen
        assert main.query_one("#prompt").value == f"{digit} bugs"
