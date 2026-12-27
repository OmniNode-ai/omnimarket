# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f11: state colours in the ANSI themes, the
picker's rows after a theme switch, and the Recent tasks headings.
Failure modes:
  G1  a Text whose own (base) style names an ANSI colour is read by Textual as
      CSS: "color(2)" is dropped, so "● Docker is running" and "Could not read
      your usage" lose their state colour in ansi-light/ansi-dark (AC155).
  G2  the picker's model rows keep onex-dark's truecolour ("Free" #e8eaf0,
      "openrouter/free" #9aa1b1) after a switch to ansi-light.
"""

from __future__ import annotations

import pytest
from rich.color import Color, ColorType

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_a23_f5_ansi_lists_omn26620 import (
    _truecolour,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

ANSI = ("ansi-light", "ansi-dark")
GREEN = {2, 10}
RED_OR_YELLOW = {1, 3, 9, 11}


def _colours(the_app: cli_tui.OnexTui, words: str) -> list[Color | None]:
    """The colours of the drawn segments inside ``words``."""
    found = []
    for strip in the_app.screen._compositor.render_strips():
        line = "".join(segment.text for segment in strip)
        if words not in line:
            continue
        start = line.index(words)
        at = 0
        for segment in strip:
            end = at + len(segment.text)
            if segment.text.strip() and at < start + len(words) and end > start:
                found.append(segment.style.color if segment.style else None)
            at = end
    return found


def _ansi(colours: list[Color | None], numbers: set[int]) -> bool:
    return bool(colours) and all(
        c is not None and c.type is ColorType.STANDARD and c.number in numbers
        for c in colours
    )


@pytest.mark.parametrize("theme", ANSI)
async def test_docker_running_is_ansi_green(theme):
    """G1."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "docker")
        await settle(pilot, 12)
        assert isinstance(the_app.screen, cli_tui.DockerScreen), the_app.screen
        the_app.screen._show_engine(None)
        await settle(pilot, 6)
        words = tui_design().words["docker_engine_ok"]
        colours = _colours(the_app, words)
        assert _ansi(colours, GREEN), (theme, colours)
        assert not _truecolour(the_app), _truecolour(the_app)[:8]


@pytest.mark.parametrize("theme", ANSI)
async def test_usage_problem_is_ansi_warning(theme):
    """G1."""
    # Amended 2026-12-24 (OMN-26620 AC206): /metering prints these words now.
    the_app = app(Backend(fail=(("metering",),)))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "metering")
        await settle(pilot, 6)
        colours = _colours(the_app, "Could not read your usage")
        assert _ansi(colours, RED_OR_YELLOW), (theme, colours)
        assert not _truecolour(the_app), _truecolour(the_app)[:8]


async def test_picker_rows_restyle_when_the_theme_changes():
    """G2: drawn in onex-dark, switched to ansi-light with the window open."""
    made, _ = _app()
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")
        made.theme = "onex-dark"
        await _wait_for_models(pilot)
        await settle(pilot)
        rows = made.screen.query_one("#mt-rows").region

        def inside(found: list[tuple[int, str, str]]) -> list[tuple[int, str, str]]:
            return [f for f in found if rows.y <= f[0] < rows.bottom]

        # Positive control: onex-dark draws the model rows in truecolour.
        assert inside(_truecolour(made))
        made.theme = "ansi-light"
        await settle(pilot, 10)
        found = inside(_truecolour(made))
        assert not found, (len(found), found[:8])
