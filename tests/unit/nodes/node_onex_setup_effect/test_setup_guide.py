"""OMN-26620: the Setup Guide is a static welcome guide.

Amended 2026-12-06 (OMN-26620 Amendment 23, item 21): the guide is now one line of
three numbered steps with their state (test_a23_lane4_first_run_omn26620.py); the
box, arrow and step-number checks below hold vacuously and are kept as history.

Four boxes (Providers, Model, Delegation, Dashboard) each say what the feature does. They show
no live status: those tabs already report it. A click or the keys 1 to 4 on an empty prompt
open the matching tab. The guide comes first, the diagram below it under its own heading, and
both go away once something is submitted.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design


class _Quiet:
    """A runner that answers every command at once with an empty success."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return 0, "{}", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        emit("{}")
        return 0


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", models=5)


async def _screen(
    app: OnexTui, size: tuple[int, int], keys: tuple[str, ...] = ()
) -> str:
    async with app.run_test(size=size) as pilot:
        for _ in range(4):
            await pilot.pause()
        if keys:
            await pilot.press(*keys)
            for _ in range(4):
                await pilot.pause()
        return "\n".join(
            "".join(segment.text for segment in strip)
            for strip in app.screen._compositor.render_strips()
        )


def _words(text: str) -> str:
    return " ".join(text.split())


async def test_the_guide_and_the_diagram_go_away_once_you_start() -> None:
    welcome = tui_design().welcome
    text = await _screen(
        OnexTui(load_status=_ready, runner=_Quiet()),
        (140, 46),
        (*"hello", "enter"),
    )
    assert welcome.guide.title not in text
    assert welcome.diagram.heading not in text
    # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the hub says Smart routing.
    assert "Smart routing" not in text


async def test_the_guide_arrows_are_still() -> None:
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 46)) as pilot:
        for _ in range(4):
            await pilot.pause()
        seen = set()
        for _ in range(5):
            seen.add("".join(str(w.render()) for w in app.query(".guide-arrow")))
            await pilot.pause(0.25)
        assert len(seen) == 1, "the guide arrows change"
        assert "●" not in next(iter(seen))


async def test_the_boxes_show_no_step_numbers() -> None:
    """Operator feedback: the 1 to 4 come off the boxes; the keys still work."""
    text = await _screen(OnexTui(load_status=_ready), (140, 46))
    assert not re.search(
        r"\b[1-4]\s{1,3}(Providers|Model|Delegation|Dashboard)", text
    )  # AC67
