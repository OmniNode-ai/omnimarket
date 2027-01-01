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

Amended 2026-12-24 (OMN-26620 AC218): the line always says where the text went.

Amended 2026-12-29 (OMN-26620 AC251): the tokens stay at 80 columns.
  R7  the tokens are left out while the saving still stands there, or before a long model
      name is shortened; or the place is cut to keep them.
  R8  a zero that the answer marks as not measured is drawn as $0.0000.

Amended 2026-12-30 (OMN-26688 AC3): the amount need not be zero.
  R13 a cost worked out at the price of another model than the one that answered is marked
      as not measured, and is drawn as an amount or with a saving.

Amended 2026-12-29 (OMN-26620 AC251): where the tokens have no room, the line says the
cost and the place in short words instead of leaving the tokens out.
  R9  a finished Cloud task shows no tokens at 80 columns, though the cloud counted them.
  R10 with two providers the tokens go, or one of the two names, also when the names are
      long and the numbers large.
  R11 the short words stand where the long ones have room, on the card, or in the copy.
  R12 the short word for a cost that nobody measured reads as an amount.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_text, until
from tests.unit.nodes.node_onex_setup_effect.test_card_time_omn26620_a29 import (
    _CLOUD,
    _TimedRunner,
    clock,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _app,
    _Models,
    models,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _app as _tui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text, _Runner
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _cloud_key,
    _sign_in,
)

__all__ = ["clock", "models", "pytestmark"]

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
_MORE = ("285 tokens", "saved $0.0006", "run 83ce12bd")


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


async def test_ac199_a_small_window_shows_one_line_with_the_tokens() -> None:
    """R1, R2."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(pilot, app)
        always = ("✓ Done", "house-model:8b", "12.4 s", "$0.0000", "on this computer")
        (line,) = _rows(app, block)
        for fact in (*always, *_MORE[:1]):
            assert fact in line, (fact, line)
        assert "saved" not in line, line
        assert not set("╭╮╰╯│─") & set(line), line
        await pilot.resize_terminal(110, 24)
        await sup.settle(pilot)
        (line,) = _rows(app, block)
        for fact in (*always, *_MORE):
            assert fact in line, (fact, line)


async def test_ac199_an_unmeasured_cost_claims_nothing_on_the_line() -> None:
    """R3, R11, R12. Amended 2026-12-29 (AC251): beside the tokens there is room for the
    short word only; the long one comes back with the room."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(pilot, app, saved=None, cost=None)
        (line,) = _rows(app, block)
        assert "285 tokens · 12.4 s · cost ? · on this computer" in line, line
        assert "$" not in line, line
        assert "saved" not in line, line
        await pilot.resize_terminal(110, 24)
        await sup.settle(pilot)
        (line,) = _rows(app, block)
        assert "285 tokens · 12.4 s · cost not measured · on this computer" in line, (
            line
        )


async def test_ac199_a_long_model_name_keeps_the_tokens_the_time_and_the_cost() -> None:
    """R4."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(
            pilot, app, model="a-provider/" + "long-name-" * 20 + "8bit"
        )
        (line,) = _rows(app, block)
        # Amended 2026-12-24 (OMN-26620 AC218): cut in its middle, it keeps both ends.
        # Amended 2026-12-29 (OMN-26620 AC251): it is cut further, so the tokens stay.
        for fact in ("✓ Done · a-provid", "…", "8bit · 285 tokens · 12.4 s", "$0.0000"):
            assert fact in line, (fact, line)
        assert line.rstrip().endswith("· on this computer"), line


async def test_ac199_the_place_stays_whole_beside_the_tokens() -> None:
    """R10, R11. Amended 2026-12-29 (OMN-26620 AC251): the tokens went here before."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        where = "sent to OpenAI and OpenRouter"
        block = await _finished(pilot, app, where=where, total_tokens=19_276)
        (line,) = _rows(app, block)
        facts = "19276 tokens · 12.4 s · $0.0000 · to OpenAI, OpenRouter"
        assert line.rstrip().endswith(facts), line
        await pilot.resize_terminal(110, 24)
        await sup.settle(pilot)
        (line,) = _rows(app, block)
        assert where in line, line


@pytest.mark.parametrize("cost", [0.0012, None])
@pytest.mark.parametrize(
    ("tokens", "seconds"), [(285, 12.4), (19_276, 112.0), (1_234_567, 1234.5)]
)
async def test_ac251_two_long_names_both_stay_beside_the_tokens(
    tokens: int, seconds: float, cost: float | None
) -> None:
    """R10."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=SMALL) as pilot:
        await sup.settle(pilot)
        block = await _finished(
            pilot,
            app,
            model="a-provider/a-long-model-name",
            total_tokens=tokens,
            seconds=seconds,
            cost=cost,
            where="sent to Reflection AI and OpenAI-Compatible",
        )
        (line,) = _rows(app, block)
        assert f"{tokens} tokens · {seconds:.1f} s · " in line, line
        one, other = line.rstrip().rsplit(" · to ", 1)[1].split(", ")
        for name, whole in ((one, "Reflection AI"), (other, "OpenAI-Compatible")):
            head, _, tail = name.partition("…")
            assert len(head) > 1, line
            assert whole.startswith(head), line
            assert whole.endswith(tail), line


@pytest.mark.parametrize(
    ("environment", "place", "whole"),
    [
        ("dev", "to Cloud (DEV)", "sent to OmniNode Cloud (DEV)"),
        ("staging", "to Cloud (STAGING)", "sent to OmniNode Cloud (STAGING)"),
        ("prod", "to OmniNode Cloud", "sent to OmniNode Cloud"),
    ],
)
async def test_ac251_a_cloud_task_shows_its_tokens(
    clock: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    environment: str,
    place: str,
    whole: str,
) -> None:
    """R9, R11, R12: a task sent with Enter in Cloud mode, from the gateway's answer to
    the line; then the card, and the copy, which keep the long words."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", environment)
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    _sign_in(tmp_path, environment)
    _cloud_key(tmp_path, load_sign_in_environments()[1][environment].gateway)
    app = _tui(_TimedRunner(clock, _CLOUD))
    async with app.run_test(size=SMALL) as pilot:
        await pilot.press("shift+tab", *"hello", "enter")
        assert await until(pilot, lambda: "✓ Done" in screen_text(app)), screen_text(
            app
        )
        (line,) = (row for row in screen_text(app).splitlines() if "✓ Done ·" in row)
        assert line.lstrip().startswith("✓ Done · cloud-mo"), line
        assert line.rstrip().endswith(f"· 412 tokens · 8.7 s · cost ? · {place}"), line
        assert whole in _log_text(app), _log_text(app)
        await pilot.resize_terminal(140, 40)
        await sup.settle(pilot)
        card = screen_text(app)
        for fact in (whole, "412", "not measured"):
            assert fact in card, (fact, card)
        assert "cost ?" not in card, card


class _Unmeasured(_Models):
    """onex whose answer says that nobody measured its cost."""

    cost = 0.0

    async def capture(
        self, argv: tuple[str, ...], stdin: object = None
    ) -> tuple[int, str, str]:
        code, out, err = await super().capture(argv, stdin)
        if argv[:1] == ("delegate",):
            document = json.loads(out)
            document["result"]["metrics"] = {
                "total_tokens": 285,
                "cost_usd": self.cost,
                "cost_measured": False,
                "cost_savings_usd": 0.0006,
            }
            out = json.dumps(document)
        return code, out, err


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize("cost", [0.0, 0.0132])
@pytest.mark.parametrize(
    ("size", "words"), [(SMALL, "cost not measured"), (LARGE, "not measured")]
)
async def test_ac199_a_cost_that_nobody_measured_is_no_amount(
    size: tuple[int, int], words: str, cost: float
) -> None:
    """R8, R13: from the answer of a run to the screen, as a line and as a card."""
    onex = _Unmeasured()
    onex.cost = cost
    app = _app(onex)
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        await pilot.press(*"hello", "enter")
        assert await until(pilot, lambda: "✓ Done" in screen_text(app)), screen_text(
            app
        )
        (block,) = (b for b in app.query(cli_tui.OutputBlock) if "285" in b.plain)
        drawn = "\n".join(_rows(app, block))
        assert "✓ Done" in drawn, drawn
        assert words in drawn, drawn
        assert "$" not in drawn, drawn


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
