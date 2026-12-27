"""OMN-26620: the table of usage by model never wraps a row (AC206: /metering prints it
under the prompt).

Failure mode (100x34, 2026-11-25): the table was fixed-width text, so in a narrower
terminal each row spilled its cost onto a second line ("not" / "measured").
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.tui_output import OutputPane

from .dplus_support import screen_lines, settle, until
from .test_metering_theme_screens import _Meter

_REPORT = {
    "runs_total": 4350,
    "spend_usd": "0.00",
    "savings_usd": "36.01",
    "tokens_in": 8000000,
    "tokens_out": 200000,
    "by_model": [
        {
            "model": "Qwen3.8-27B",
            "runs": 4310,
            "tokens_in": 7800000,
            "tokens_out": 200000,
            "spend_usd": "0.00",
        },
        {
            "model": "Beam-1.0-501B-A23B",
            "runs": 39,
            "tokens_in": 170000,
            "tokens_out": 6600,
        },
        {
            "model": "cohere/north-mini-code:free",
            "runs": 1,
            "tokens_in": 0,
            "tokens_out": 0,
        },
    ],
}


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", models=5)


@pytest.mark.parametrize("size", [(140, 46), (100, 34), (80, 30)])
async def test_each_model_is_one_row_with_its_cost(size: tuple[int, int]) -> None:
    app = OnexTui(runner=_Meter(_REPORT), load_status=_ready)
    async with app.run_test(size=size) as pilot:
        for key in "/metering":
            await pilot.press("slash" if key == "/" else key)
        await pilot.press("enter")
        output = app.query_one("#output", OutputPane)
        assert await until(pilot, lambda: bool(output.blocks))
        await settle(pilot)
        box = output.region
        lines = screen_lines(app)[box.y : box.bottom]
        # in a larger window the table stands in a frame
        rows = [line[box.x : box.right].strip(" │") for line in lines]
        body = [row for row in rows if row]
        # the heading, one row per model and All time, nothing spilled over; then
        # what the savings are
        head = next(at for at, row in enumerate(body) if row.startswith("Model"))
        table = body[head : head + 5]
        assert table[4].startswith("All time"), body
        local = _REPORT["by_model"][0]["model"]
        assert any(local in r and "$0.00" in r for r in table), body
        assert any("Beam" in r and "Not measured" in r for r in table), body
        assert body[head + 5].startswith("Savings are modelled"), body
