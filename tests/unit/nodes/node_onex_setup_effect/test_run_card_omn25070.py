# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A finished task is drawn as a card under its answer (operator's design, 2026-12-01).

Failure modes:
  K1  a fact is missing: the model, tokens, time, cost, what was saved, or the run.
  K2  an unmeasured cost is drawn as $0.0000, or a saving or a percent is claimed for it.
  K3  a narrow terminal cuts a value or draws a line wider than the screen.
  K4  copying a block gives the box's lines instead of the words.
  K5  a name with markup or a very long one breaks the card.
  K7  the three boxes do not line up, or one of them has no border.
  K8  a pill's last cell is cut, or a fill is mixed from a background that the
      terminal replaces, so it turns black.
  K9  with no percent to show, the facts are squeezed to the left.
  K6  the percent is not what the two measured numbers say.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping

import pytest
from rich.console import Console

from omnimarket.nodes.node_onex_setup_effect import cli_theme, cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit

_RUN: dict[str, object] = {
    "model": "Qwen3.8-27B",
    "tokens_in": 280,
    "tokens_out": 5,
    "total_tokens": 285,
    "seconds": 0.9,
    "cost": 0.0,
}


def _drawn(
    width: int,
    saved: float | None = 0.0006,
    run: str = "83ce12bd",
    **changed: object,
) -> str:
    out = io.StringIO()
    record: Mapping[str, object] = {**_RUN, **changed}
    Console(file=out, width=width, color_system=None).print(
        cli_tui.RunCard(record, saved, run)
    )
    return out.getvalue()


@pytest.mark.parametrize("width", [140, 100, 76, 60, 44, 36])
def test_every_fact_is_on_the_card_and_fits(width: int) -> None:
    """K1, K3."""
    shown = _drawn(width)
    for fact in ("Qwen3.8-27B", "285", "0.9 s", "$0.0000", "$0.0006", "83ce12bd"):
        assert fact in shown, (fact, shown)
    assert all(len(line) <= width for line in shown.splitlines()), shown
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): one name each thing: "✓ Done".
    for label in ("✓ Done", "Model", "Tokens", "Cost", "Saved", "100%"):
        assert label in shown, (label, shown)


@pytest.mark.parametrize("width", [140, 44])
def test_an_unmeasured_cost_claims_nothing(width: int) -> None:
    """K2."""
    shown = _drawn(width, saved=None, cost=None)
    assert shown.count("not measured") == 2, shown
    assert "$" not in shown
    assert "%" not in shown


@pytest.mark.parametrize(
    ("cost", "saved", "percent"),
    [(0.0, 0.0006, "100%"), (0.001, 0.003, "75%"), (0.9, 0.004, "<1%")],
)
def test_the_percent_is_what_the_numbers_say(
    cost: float, saved: float, percent: str
) -> None:
    """K6: never rounded up to 100% while something was paid."""
    assert percent in _drawn(120, saved=saved, cost=cost)
    assert "100%" not in _drawn(120, saved=9.9999, cost=0.0001)


@pytest.mark.parametrize("saved", [0.0, None])
def test_nothing_saved_shows_no_percent(saved: float | None) -> None:
    """K2: a measured cost with no saving."""
    shown = _drawn(120, saved=saved, cost=0.01)
    assert "%" not in shown
    assert "$0.0100" in shown


@pytest.mark.parametrize("width", [120, 44])
def test_a_hostile_or_long_name_stays_inside(width: int) -> None:
    """K5."""
    shown = _drawn(width, model="[b]m[/b]" + "x" * 300)
    assert "[b]m[/b]" in shown
    assert all(len(line) <= width for line in shown.splitlines()), shown


@pytest.mark.parametrize("missing", ["tokens", "seconds", "run"])
def test_a_missing_fact_leaves_no_word_behind(missing: str) -> None:
    """K1."""
    none = {"tokens_in": None, "tokens_out": None, "total_tokens": None}
    if missing == "tokens":
        shown = _drawn(120, **none)
        assert "Tokens" not in shown
    elif missing == "seconds":
        shown = _drawn(120, seconds=None)
        assert " s " not in shown
    else:
        shown = _drawn(120, run="")
        assert "Run" not in shown
    assert "None" not in shown


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_a_task_draws_the_card_and_copies_words(size: tuple[int, int]) -> None:
    """K1, K4, on the real path: ask, answer, card."""
    reply = json.dumps(
        {
            "run_id": "83ce12bd-0000",
            "result": {
                "response": "4",
                "model_name": "Qwen3.8-27B",
                "metrics": {
                    "cost_usd": 0.0,
                    "cost_measured": True,
                    "cost_savings_usd": 0.0006,
                    "input_tokens": 280,
                    "output_tokens": 5,
                    "total_tokens": 285,
                    "latency_ms": 900,
                },
            },
        }
    )
    app = sup.app(_Runner([]))

    async def capture(
        argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return 0, reply, ""

    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        vars(app._runner)["capture"] = capture
        app._finish_welcome()
        await app._delegate("what is the value of 2+2?")
        await sup.settle(pilot)
        shown = sup.screen_text(app)
        facts = app.query_one("#output", cli_tui.OutputPane).blocks[-1]
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): one name each thing: "✓ Done".
    assert "✓ Done" in shown, shown
    assert shown.count("what is the value of 2+2?") == 1, shown
    for word in ("Qwen3.8-27B", "285", "saved $0.0006", "run 83ce12bd"):
        assert word in facts.plain, facts.plain
    assert not set("╭╮╰╯│") & set(facts.plain)


@pytest.mark.parametrize("size", [(200, 50), (140, 40), (80, 24)])
async def test_the_question_answer_and_card_line_up(size: tuple[int, int]) -> None:
    """K7: the first card was indented, so its edge was not under the answer's."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        pane = app.query_one("#output", cli_tui.OutputPane)
        pane.clear()
        pane.write(cli_tui.task_echo_renderable("q"), kind="user")
        pane.write(cli_tui.answer_renderable("4"), kind="answer", plain="4")
        pane.write(cli_tui.RunCard(_RUN, 0.0006, "83ce12bd"), kind="facts", plain="x")
        await sup.settle(pilot)
        blocks = pane.blocks[-3:]
        assert len({(b.region.x, b.region.width) for b in blocks}) == 1
        # Amended 2026-12-23 (OMN-26620 AC199): one line in a small window.
        small = size == (80, 24)
        assert blocks[1].styles.border_top[0] == "round"
        assert blocks[2].styles.border_top[0] == ("" if small else "round")
        assert [b.region.height for b in blocks] == [1, 3, 1 if small else 6]


async def test_a_pill_is_whole_and_only_the_question_is_filled() -> None:
    """K8, seen in a picture of the first version."""
    app = sup.app(_Runner([]))
    async with app.run_test(size=(140, 40)) as pilot:
        app.theme = "onex-dark"
        app._finish_welcome()
        await sup.settle(pilot)
        pane = app.query_one("#output", cli_tui.OutputPane)
        pane.clear()
        pane.write(cli_tui.answer_renderable("4"), kind="answer", plain="4")
        pane.write(cli_tui.RunCard(_RUN, 0.0006, "83ce12bd"), kind="facts", plain="x")
        await sup.settle(pilot)
        assert [b.styles.background.a for b in pane.blocks] == [0, 0]
        lines = [list(strip) for strip in app.screen._compositor.render_strips()]
        plain = cli_theme.colours_for(app).chip.lower()
        filled = [
            "".join(
                part.text
                for part in line
                if part.style
                and part.style.bgcolor
                and part.style.bgcolor.get_truecolor().hex.lower() == plain
            )
            for line in lines
        ]
    for words in ("100% \u2193", "0.9 s"):
        pill = next((text for text in filled if words in text), "")
        assert pill.startswith("\u00a0"), filled
        assert pill.endswith("\u00a0"), filled


@pytest.mark.parametrize("saved", [0.0006, None])
def test_the_facts_spread_over_a_wide_card(saved: float | None) -> None:
    """K9: with no percent the facts were squeezed to the left."""
    line = next(x for x in _drawn(140, saved=saved).splitlines() if "Tokens" in x)
    assert line.index("Cost") > 60, line
