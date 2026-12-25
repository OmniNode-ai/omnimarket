# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC199: a finished task is one line in a small window, a card in a large one.

At 80x24 the card took 8 of the 24 rows, so a short answer was pushed off the screen by
the facts about it.

Failure modes this catches:
  R1  a small window still draws the card, or the line folds onto a second row.
  R2  the line leaves out what matters: that it is done, the model, the time, the cost.
  R3  a cost that nobody measured reads as nothing paid, or a saving is claimed for it.
  R4  a long model name pushes the time and the cost off the line.
  R5  a large window lost the card, or a window made larger or smaller keeps the old
      drawing.
  R6  copying the line gives less than copying the card.

Amended 2026-12-24 (OMN-26620 AC218): the line always says where the text went, so the
tokens are left out at 80 columns.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SMALL, LARGE = (80, 24), (130, 38)
_RUN: dict[str, object] = {
    "model": "house-model:8b",
    "tokens_in": 280,
    "tokens_out": 5,
    "total_tokens": 285,
    "seconds": 12.4,
    "cost": 0.0,
    "where": "on this computer",
}
_COPIED = "house-model:8b\nrun 83ce12bd"
#: What is left out where there is no room, the last first.
_MORE = ("saved $0.0006", "285 tokens", "run 83ce12bd")


async def _finished(
    pilot: Any, app: Any, saved: float | None = 0.0006, **changed: object
) -> cli_tui.OutputBlock:
    """The block of a finished task, drawn on the real page."""
    app._finish_welcome()
    pane = app.query_one("#output", cli_tui.OutputPane)
    pane.write(cli_tui.answer_renderable("4"), kind="answer", plain="4")
    card = cli_tui.RunCard({**_RUN, **changed}, saved, "83ce12bd")
    pane.write(card, kind="facts", plain=_COPIED)
    await sup.settle(pilot)
    block: cli_tui.OutputBlock = pane.blocks[-1]
    return block


def _rows(app: Any, block: cli_tui.OutputBlock) -> list[str]:
    """What the screen shows where the block is."""
    lines = [
        "".join(part.text for part in strip)
        for strip in app.screen._compositor.render_strips()
    ]
    return lines[block.region.y : block.region.bottom]


async def test_ac199_a_small_window_shows_one_line() -> None:
    """R1, R2."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(pilot, app)
        always = ("✓ Done", "house-model:8b", "12.4 s", "$0.0000", "on this computer")
        (line,) = _rows(app, block)
        for fact in (*always, *_MORE[:1]):
            assert fact in line, (fact, line)
        assert not set("╭╮╰╯│─") & set(line), line
        await pilot.resize_terminal(110, 24)
        await sup.settle(pilot)
        (line,) = _rows(app, block)
        for fact in (*always, *_MORE):
            assert fact in line, (fact, line)


async def test_ac199_an_unmeasured_cost_claims_nothing_on_the_line() -> None:
    """R3."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(pilot, app, saved=None, cost=None)
        (line,) = _rows(app, block)
        assert "cost not measured" in line, line
        assert "$" not in line, line
        assert "saved" not in line, line


async def test_ac199_a_long_model_name_keeps_the_time_and_the_cost() -> None:
    """R4."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(
            pilot, app, model="a-provider/" + "long-name-" * 20 + "8bit"
        )
        (line,) = _rows(app, block)
        # Amended 2026-12-24 (OMN-26620 AC218): cut in its middle, it keeps both ends.
        for fact in ("✓ Done · a-provider/", "…", "8bit · 12.4 s", "$0.0000"):
            assert fact in line, (fact, line)


async def test_ac199_the_drawing_follows_the_window() -> None:
    """R5, R6."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=LARGE) as pilot:
        await sup.settle(pilot)
        block = await _finished(pilot, app)
        card = _rows(app, block)
        assert len(card) == 6, card
        assert card[0].strip().startswith("╭"), card
        for word in ("Model", "Tokens", "Cost", "Saved", "run 83ce12bd"):
            assert word in "\n".join(card), (word, card)
        await pilot.resize_terminal(*SMALL)
        await sup.settle(pilot)
        assert len(_rows(app, block)) == 1, _rows(app, block)
        assert block.plain == _COPIED
        await pilot.resize_terminal(*LARGE)
        await sup.settle(pilot)
        assert _rows(app, block) == card
