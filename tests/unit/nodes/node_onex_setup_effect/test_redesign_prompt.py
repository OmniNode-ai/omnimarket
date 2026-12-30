# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 mockups-v2: the prompt row is a marker and a borderless input, and
a bare ? on an empty prompt shows help. Drawn by a Textual pilot at 80x24 and
140x40.

Failure modes:
  R1  the prompt is a bordered box with no marker, and says ONEX in capitals.
  R2  ? does nothing on an empty prompt, or eats the question mark of a typed task.
  R3  the footer does not list the ? key the mockup shows.
"""

from __future__ import annotations

import pytest
from textual.widgets import Input, Static

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyFooter,
    ModelTuiStatus,
    OnexTui,
    OutputPane,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import until

pytestmark = pytest.mark.unit

_SIZES = [(80, 24), (140, 40)]


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Last-Model", models=3, delegation="hook")


async def _settle(pilot: object) -> None:
    for _ in range(4):
        await pilot.pause()


def _log(app: OnexTui) -> str:
    return " ".join(
        str(line.text) for line in app.query_one("#output", OutputPane).lines
    )


@pytest.mark.parametrize(("width", "height"), _SIZES)
async def test_the_prompt_is_a_marker_and_a_borderless_input(
    width: int, height: int
) -> None:
    """R1."""
    design = tui_design()
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(width, height)) as pilot:
        await _settle(pilot)
        prompt = app.query_one("#prompt", Input)
        mark = app.query_one("#promptmark", Static)
        assert str(mark.render()).strip() == design.glyphs.prompt
        assert mark.region.y == prompt.region.y  # one row
        assert mark.region.right <= prompt.region.x
        assert prompt.region.height == 1
        assert prompt.styles.border.top[0] == ""  # no box
        # Amended 2026-12-24 (OMN-26620 AC217): with a model the empty prompt offers a
        # first task; without one it says what onex does. Amended 2026-12-27 (AC2): the
        # words after a long file name are the shorter ones, so nothing is cut.
        ends = tuple(
            words.partition("{example}")[2] for words in design.prompt_examples
        )
        assert all(ends)
        assert await until(pilot, lambda: prompt.placeholder.endswith(ends)), (
            prompt.placeholder
        )
        assert len(prompt.placeholder) <= prompt.content_region.width
        assert "onex" in design.prompt_placeholder
        assert "ONEX" not in design.prompt_placeholder
        assert prompt.region.bottom <= height


async def test_a_bare_question_mark_shows_help() -> None:
    """R2: on an empty prompt ? is the help key."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot)
        await pilot.press("question_mark")
        await _settle(pilot)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): ? opens the one
        # keys window, as on every page; /help still writes the help.
        assert type(app.screen).__name__ == "KeysScreen", app.screen
        assert str(app.screen.query_one("#keys-panel").border_title) == "Keys · Start"
        assert " ".join(tui_design().help.split())[:40] not in _log(app)
        assert app.query_one("#prompt", Input).value == ""


async def test_a_question_mark_inside_a_task_is_typed_not_taken() -> None:
    """R2: once there is text, ? is part of it."""
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot)
        await pilot.press("w", "h", "y", "question_mark")
        await _settle(pilot)
        assert app.query_one("#prompt", Input).value == "why?"
        assert " ".join(tui_design().help.split())[:40] not in _log(app)


def test_the_footer_lists_the_help_key_in_the_mockup_order() -> None:
    """R3: / commands · ↑↓ history · ctrl+p palette · ? help · ctrl+c quit."""
    line = KeyFooter().render("main", 200).plain
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): one name each thing: the window ? opens is "keys" on every page.
    order = ["/ commands", "↑↓ history", "ctrl+p palette", "? keys", "ctrl+c quit"]
    assert [line.index(x) for x in order] == sorted(line.index(x) for x in order)
