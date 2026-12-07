"""OMN-26620: /theme is a full screen like /config, outside the tabs.

AC48 moved /metering into the Dashboard (test_metering_in_dashboard_omn26620);
/theme lists every theme, previews the highlighted one
on the whole screen with its colour swatches, Enter keeps it and Esc puts the old one back.
Each test was red on the previous head: the screen did not exist.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_REPORT = {
    "runs_total": 300,
    "spend_usd": "0.50",
    "savings_usd": "3.00",
    "tokens_in": 9000,
    "tokens_out": 1200,
    "by_model": [
        {
            "model": "Qwen3.8-27B",
            "runs": 200,
            "tokens_in": 6000,
            "tokens_out": 800,
            "spend_usd": "0.30",
        },
        {"model": "Beam-1.0", "runs": 100, "tokens_in": 3000, "tokens_out": 400},
    ],
}


class _Meter:
    """A runner whose metering answer is chosen per test."""

    def __init__(self, report: object, code: int = 0) -> None:
        self._out = json.dumps(report) if report is not None else ""
        self._code = code

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return self._code, self._out, ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        emit(self._out)
        return self._code


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", models=2)


async def _open(
    command: str, runner: object, size: tuple[int, int] = (140, 40)
) -> tuple[str, str]:
    app = OnexTui(load_status=_ready, runner=runner)
    async with app.run_test(size=size) as pilot:
        for _ in range(3):
            await pilot.pause()
        await pilot.press(*command, "enter")
        for _ in range(12):
            await pilot.pause(0.1)
        text = "\n".join(
            "".join(segment.text for segment in strip)
            for strip in app.screen._compositor.render_strips()
        )
        return type(app.screen).__name__, text


async def test_theme_is_not_a_tab() -> None:
    await _open("/theme", _Meter(_REPORT))
    assert [spec.id for spec in tui_design().tabs] == [
        "config",
        "model",
        "delegation",
        "dashboard",
        "docker",
    ]


async def test_theme_opens_a_full_screen_that_lists_every_theme_with_swatches() -> None:
    kind, text = await _open("/theme", _Meter(_REPORT))
    assert kind == "ThemeScreen"
    for name in ("onex-dark", "onex-light", "nord"):
        assert name in text, name
    assert tui_design().words["themes_preview_title"] in text
    assert "██" in text, "the colour swatches are missing"


async def test_highlighting_a_theme_previews_it_and_escape_puts_the_old_one_back() -> (
    None
):
    app = OnexTui(load_status=_ready, runner=_Meter(_REPORT))
    async with app.run_test(size=(140, 40)) as pilot:
        for _ in range(3):
            await pilot.pause()
        before = str(app.theme)
        await pilot.press(*"/theme", "enter")
        for _ in range(8):
            await pilot.pause(0.1)
        await pilot.press("down")
        for _ in range(3):
            await pilot.pause()
        assert str(app.theme) != before, "the highlighted theme is not previewed"
        await pilot.press("escape")
        for _ in range(4):
            await pilot.pause()
        assert str(app.theme) == before
