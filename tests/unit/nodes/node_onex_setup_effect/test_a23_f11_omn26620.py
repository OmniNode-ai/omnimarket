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
  G3  the Cost heading sits on the panel border ~100 columns from the costs at
      200x50 (lane 5, D39c): the headings must stand over their columns.
  G4  a status word is cut ("Fail…") when the columns overrun the row.
"""

from __future__ import annotations

import pytest
from rich.color import Color, ColorType

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
    usage,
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
SIZES = [(80, 24), (120, 34), (200, 50)]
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
    # Amended 2026-12-06 (OMN-26620, screen review R1-15): "Could not read"
    # shows only when nothing was read; with a readable week By model shows
    # the week, so this case reads no week and opens By model as /metering.
    the_app = app(reading=lambda: usage().model_copy(update={"days": ()}))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot, theme)
        await command(pilot, "dashboard")
        the_app.screen.focus_usage = True
        the_app.screen._metering = "failed"
        the_app.screen._show_metering()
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


def _failed_usage(title: str | None = None):
    shown = usage(task_title=title)
    recent = list(shown.recent)
    recent[1] = recent[1].model_copy(update={"ok": False})
    return shown.model_copy(update={"recent": tuple(recent)})


@pytest.mark.parametrize("size", SIZES)
async def test_recent_headings_stand_over_their_columns(size):
    """G3."""
    shown = _failed_usage()
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        lines = screen_lines(the_app)
        panel = one(the_app, "#recent-panel").region
        words = tui_design().words
        border = lines[panel.y]
        assert words["delegation_cost"] not in border, border
        heads = [
            ln
            for ln in lines[panel.y + 1 : panel.bottom]
            if words["delegation_cost"] in ln
        ]
        assert len(heads) == 1, "\n".join(lines)
        (head,) = heads
        task_h = head.index(words["delegation_head_task"])
        model_h = head.index(words["delegation_head_model"])
        status_h = head.index(words["delegation_head_status"])
        cost_end = head.index(words["delegation_cost"]) + len(words["delegation_cost"])
        listed = one(the_app, "#recent").region
        rows = [
            ln
            for ln in lines[listed.y : listed.bottom]
            if any(t.title in ln for t in shown.recent)
        ]
        assert len(rows) >= 2, "\n".join(lines)
        for task, row in zip(shown.recent, rows, strict=False):
            name = task.model.rsplit("/", 1)[-1]
            outcome = words["delegation_done" if task.ok else "delegation_failed_task"]
            cost = (
                f"${task.cost_usd:.2f}"
                if task.cost_usd is not None
                else words["delegation_cost_unknown"]
            )
            assert row.index(task.title) == task_h, (head, row)
            assert row.index(name) == model_h, (head, row)
            assert row.index(outcome) == status_h, (head, row)
            assert row.rstrip(" │").endswith(cost), (head, row)
            assert row.rstrip(" │").rindex(cost) + len(cost) == cost_end, (head, row)


@pytest.mark.parametrize("size", SIZES)
async def test_status_words_are_never_cut(size):
    """G4: a 90-character title and a failed task: every status whole."""
    long = ("refactor the payment reconciliation module " * 3)[:90]
    shown = _failed_usage(long)
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        lines = screen_lines(the_app)
        text = "\n".join(lines)
        words = tui_design().words
        listed = one(the_app, "#recent").region
        rows = [
            ln
            for ln in lines[listed.y : listed.bottom]
            if any(t.title[:20] in ln for t in shown.recent)
        ]
        assert len(rows) >= 2, text
        for row in rows:
            assert (
                words["delegation_done"] in row
                or words["delegation_failed_task"] in row
            ), row
        assert words["delegation_failed_task"] in text, text
        assert "Fail…" not in text, text
        assert "Don…" not in text, text
