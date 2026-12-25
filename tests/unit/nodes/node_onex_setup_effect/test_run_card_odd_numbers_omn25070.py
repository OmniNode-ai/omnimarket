"""OMN-25070: the numbers of a run come from a backend, so any of them can be odd.

Failure modes, each found by the review of 2026-12-01:
  R1  a NaN, infinite or negative cost crashes the card when it is drawn.
  R2  a NaN or infinite saving crashes it; a loss is drawn as a gain in green.
  R3  a run time that is not a number crashes the task, so the answer is lost,
      or is drawn: the card shows the time waited (OMN-26620 AC180).
  R4  a bool is drawn as a token count, or one side alone as the total.
  R6  a number too large to be one (10**400, 1e307) crashes the arithmetic.
  R7  an answer's or run id's control characters reach the terminal.
  R5  a model name's control characters reach the terminal.
"""

from __future__ import annotations

import io
import json
import re

import pytest
from rich.console import Console

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit

_HUGE = [10**400, 1e307, 1e308]
_ODD = [float("nan"), float("inf"), float("-inf"), -0.5, True, "abc", [1]]


async def _card(metrics: dict[str, object], model: str = "Qwen3.8-27B") -> str:
    document = {
        "status": "success",
        "run_id": "175dde92-4151-4d52-ac68-aca5e4042afd",
        "result": {"model_name": model, "response": "hello", "metrics": metrics},
    }
    app = sup.app(_Runner([], captured=json.dumps(document) + "\n"))
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.settle(pilot)
        pane = app.query_one("#output", cli_tui.OutputPane)
        pane.clear()
        await app._delegate("hi")
        await sup.settle(pilot)
        assert pane.blocks[-2].has_class("-answer")
        assert pane.blocks[-1].has_class("-facts")
        out = Console(file=io.StringIO(), width=140, record=True)
        out.print(pane.blocks[-1].content)
        return out.export_text()


@pytest.mark.parametrize("value", _ODD, ids=repr)
async def test_an_odd_cost_is_not_measured(value: object) -> None:
    """R1."""
    shown = await _card({"cost_usd": value, "cost_savings_usd": 0.5})
    assert shown.count("not measured") == 2, shown
    assert "%" not in shown


@pytest.mark.parametrize("value", [v for v in _ODD if v != -0.5], ids=repr)
async def test_an_odd_saving_is_left_out(value: object) -> None:
    """R2."""
    shown = await _card({"cost_usd": 0.001, "cost_savings_usd": value})
    assert "Saved" not in shown, shown
    assert "%" not in shown


async def test_a_loss_is_shown_as_a_loss() -> None:
    """R2."""
    shown = await _card({"cost_usd": 0.6, "cost_savings_usd": -0.5})
    assert "-$0.5000" in shown, shown
    assert "%" not in shown
    card = cli_tui.RunCard({"cost": 0.6}, -0.5, "")
    assert [f[3] for f in card._facts() if f[2] == "-$0.5000"] == ["warning"]


@pytest.mark.parametrize("value", [*_ODD, *_HUGE], ids=repr)
async def test_an_odd_time_is_never_drawn(value: object) -> None:
    """R3."""
    shown = await _card({"cost_usd": 0.0, "latency_ms": value})
    assert re.search(r"◷ \d{1,3}\.\d s", shown), shown


@pytest.mark.parametrize(
    "metrics",
    [
        {"total_tokens": True},
        {"total_tokens": -3},
        {"total_tokens": float("nan")},
        {"input_tokens": 100},
        {"output_tokens": 100},
        {"input_tokens": True, "output_tokens": 100},
    ],
    ids=repr,
)
async def test_tokens_that_are_not_a_total_are_left_out(
    metrics: dict[str, object],
) -> None:
    """R4."""
    assert "Tokens" not in await _card({"cost_usd": 0.0, **metrics})


@pytest.mark.parametrize("bad", ["\x1b", "\x07", "\x9b", "‮"], ids=ascii)
async def test_a_model_name_sends_no_control_character(bad: str) -> None:
    """R5."""
    shown = await _card({"cost_usd": 0.0}, model=f"good{bad}]0;name")
    assert bad not in shown
    assert "good" in shown


@pytest.mark.parametrize("key", ["cost_usd", "cost_savings_usd", "total_tokens"])
@pytest.mark.parametrize("value", _HUGE, ids=["int", "e307", "e308"])
async def test_a_number_too_large_to_be_one_is_left_out(key: str, value: float) -> None:
    """R6."""
    good = {
        "cost_usd": 0.001,
        "cost_savings_usd": 0.003,
        "total_tokens": 285,
    }
    drawn = {"cost_usd": "$0.0010", "cost_savings_usd": "$0.0030"}
    drawn |= {"total_tokens": "285"}
    assert drawn[key] in await _card(good)  # the good value is drawn
    assert drawn[key] not in await _card({**good, key: value})


@pytest.mark.parametrize("saved", [1e307, 1e308])
@pytest.mark.parametrize("cost", [0.0, 1e308])
def test_the_card_itself_draws_a_huge_saving(saved: float, cost: float) -> None:
    """R6."""
    out = Console(file=io.StringIO(), width=140, record=True)
    out.print(cli_tui.RunCard({"cost": cost}, saved, "abc"))
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): one name each thing: "✓ Done".
    assert "✓ Done" in out.export_text()


@pytest.mark.parametrize("bad", ["\x1b", "\x9b", "\x08"], ids=ascii)
async def test_an_answer_sends_no_control_character(bad: str) -> None:
    """R7."""
    text = f"one{bad}[2J\n\n```python\nx = '{bad}'\n\ty\n```\n"
    out = Console(file=io.StringIO(), width=140, record=True)
    out.print(cli_tui.answer_renderable(text))
    shown = out.export_text()
    assert bad not in shown
    assert "one" in shown
    assert "x = ''" in shown


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), "1e400", 10**400])
def test_a_token_count_with_no_end_is_shown_not_raised(value: object) -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import TaskCard

    assert TaskCard._format_tokens(value) == str(value)[:40]
