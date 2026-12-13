# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The page improvements the operator approved on 2026-12-05 ("all", items 2, 4-7).

Failure modes, each with a case below:
  D1  Delegation's Today pair says "Failed → Claude" for answers that went back
      to Claude, and its bar is one colour, so yours and Claude's cannot be told
      apart at a glance.
  D2  a recent task that went back to Claude reads "Failed → Claude" in its row,
      and the marks have no glyph.
  D3  the space below the recent tasks is empty: the highlighted task's answer
      shows only after enter opens another page.
  D4  Dashboard's Last 7 days shows no chart when savings are not measured, so a
      week of tasks draws nothing.
  D5  Dashboard repeats the all-time figures as a sentence above the table.
  D6  Docker's stack panel repeats the start key the key line already shows.
  D7  a provider you can add says nothing about what enter does.
  D8  ticking a found model with space leaves "Nothing ticked yet".
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiDay,
    ModelTuiModelUse,
    ModelTuiTask,
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    screen_cells,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_DAY = date(2026, 12, 5)
_TASKS = (  # minute, title, ok, back to Claude, answer
    (46, "write 1k lines about AI?", False, True, ""),
    (
        40,
        "Python code for even odd",
        True,
        False,
        "if num % 2 == 0:\n    print('Even')",
    ),
    (37, "2+2", True, False, "2 + 2 = **4**"),
    (36, "What is AI?", True, False, "AI is software that learns."),
    (35, "What happened with Nvidia CEO?", False, True, ""),
)


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 5, 14, minute, tzinfo=UTC)


def _usage() -> ModelTuiUsage:
    earlier = [date(2026, 11, 29), date(2026, 11, 30)] + [
        date(2026, 12, d) for d in range(1, 5)
    ]
    days = (
        *(ModelTuiDay(day=d, tasks=0, tokens=0) for d in earlier),
        ModelTuiDay(
            day=_DAY,
            tasks=5,
            tokens=10_812,
            unknown_spend=5,
            by_model=(ModelTuiModelUse(model=QWEN, tasks=5, tokens=10_812),),
        ),
    )
    recent = tuple(
        ModelTuiTask(at=_at(m), title=t, model=QWEN, ok=ok, returned_to_claude=back)
        for m, t, ok, back, _ in _TASKS
    )
    return ModelTuiUsage(
        order=(QWEN,), days=days, recent=recent, handled_today=3, kept_today=2
    )


def _history() -> tuple[PastTask, ...]:
    return tuple(
        PastTask(
            at=_at(m),
            prompt=t,
            answer=a,
            model=QWEN,
            ok=ok,
            saved_usd=None,
            returned_to_claude=back,
        )
        for m, t, ok, back, a in _TASKS
    )


def _colour(the_app, role: str) -> Color:
    return Color.parse(the_app.theme_variables[role])


def _near(found: str | None, wanted: Color) -> bool:
    if not found:
        return False
    a = Color.parse(found)
    return max(abs(a.r - wanted.r), abs(a.g - wanted.g), abs(a.b - wanted.b)) <= 2


def _colours_of(the_app, glyph: str) -> list[str]:
    return [
        (c.fg or "") for row in screen_cells(the_app) for c in row if c.char == glyph
    ]


async def _delegation(pilot) -> None:
    await start(pilot)
    await command(pilot, "delegation")
    await settle(pilot, 20)


@pytest.fixture
def history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "read_history", lambda *_: _history())


async def test_today_says_back_to_claude_with_a_two_colour_bar(history) -> None:
    """D1."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _delegation(pilot)
        shown = " ".join(screen_text(the_app).split())
        bar = _colours_of(the_app, "━")
        success, warning = _colour(the_app, "success"), _colour(the_app, "warning")
    assert "2 back to Claude" in shown, shown
    assert "Failed → Claude" not in shown, shown
    assert any(_near(c, success) for c in bar), bar
    assert any(_near(c, warning) for c in bar), bar


async def test_each_task_row_has_a_coloured_mark(history) -> None:
    """D2."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _delegation(pilot)
        shown = " ".join(screen_text(the_app).split())
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): ↩ has a colour-emoji form; the hand-back mark is now ←.
        done, back = _colours_of(the_app, "✓"), _colours_of(the_app, "←")
        success, warning = _colour(the_app, "success"), _colour(the_app, "warning")
    assert "✓ Done" in shown, shown
    assert "← Claude" in shown, shown
    assert done, "no ✓ on screen"
    assert all(_near(c, success) for c in done), done
    assert back, "no ← on screen"
    assert all(_near(c, warning) for c in back), back


async def test_the_highlighted_task_shows_its_answer_below(history) -> None:
    """D3."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _delegation(pilot)
        the_app.screen.action_focus_recent()
        await settle(pilot, 6)
        await pilot.press("down")
        await settle(pilot, 20)
        first = screen_text(the_app)
        await pilot.press("down")
        await settle(pilot, 20)
        second = screen_text(the_app)
        assert isinstance(the_app.screen, cli_tui.DelegationScreen), the_app.screen
    assert "print('Even')" in first, first
    assert "2 + 2 = 4" in " ".join(second.split()), second
    assert "**" not in second, second


async def test_the_week_charts_tasks_when_savings_are_not_measured() -> None:
    """D4, D5."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await settle(pilot, 30)
        chart = str(the_app.screen.query_one("#week-chart").render())
        drawn = the_app.screen.query_one("#week-chart").display
        shown = screen_text(the_app)
    assert drawn, shown
    assert "█" in chart, chart
    assert "Sat" in chart, chart
    assert "All time:" not in shown, shown


async def test_the_docker_panel_does_not_repeat_the_start_key() -> None:
    """D6."""
    backend = Backend()
    backend._by_command[("stack", "status")] = json.dumps({"stack": []})
    the_app = app(backend)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 20)
        panel = str(the_app.screen.query_one("#docker-action").render())
        visible = the_app.screen.query_one("#docker-action").display
        hint = screen_text(the_app).splitlines()[-1]
    assert not visible or not panel.strip(), panel
    assert "s start" in hint, hint


async def test_a_provider_you_can_add_says_what_enter_does() -> None:
    """D7."""
    the_app = app()
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await settle(pilot, 12)
        await pilot.press("down", "down")  # past the heading, onto Anthropic
        await settle(pilot, 6)
        # AC25 amended 2026-12-05: the selected row's bar is in the margin.
        lines = screen_text(the_app).replace("\u258c", " ").splitlines()
    # The list row, not the details panel titled "Anthropic" beside it.
    anthropic = next(line for line in lines if "│  Anthropic " in line)
    assert "add a key" in anthropic, anthropic


async def test_ticking_with_space_fills_the_basket() -> None:
    """D8."""
    backend = Backend()
    backend._by_command[("models", "discover")] = json.dumps(
        {"models": ["Local-8-27B"]}
    )
    made = app(
        backend, chosen=lambda: ModelTuiSelection(entries=(model_entry(_FIRST),))
    )
    async with made.run_test(size=(180, 46)) as pilot:
        await _enter(pilot, made, "local")
        made.screen.query_one("#ks-field").value = "http://192.0.2.10"
        await pilot.press("enter")
        await _wait_for_models(pilot)
        found = made.screen.query_one("#found", ModelTable)
        found.query_one("#mt-rows").focus()
        await settle(pilot)
        await pilot.press("space")
        await settle(pilot, 8)
        basket = str(made.screen.query_one("#basket").render())
    assert "Nothing ticked yet" not in basket, basket
