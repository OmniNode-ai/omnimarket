# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The page differences from the approved D+ pictures found in review (OMN-26620).

Failure modes, one test group each:
  R6  at 80x24 the Model page cuts names, or shows a table instead of the
      Models and Details panels.
  R7  the Config page is a bare table with tabs and buttons.
  R8  the delegation switch sits in a selection tint.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from textual.widgets import Button, DataTable

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ProvidersScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiModelTest,
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    AION3,
    GEMINI,
    QWEN,
    THEMES,
    Backend,
    app,
    command,
    offline,
    panels,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    lines_of,
    same_colour,
    span_of,
    text_of,
    tint,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("theme", THEMES)
async def test_model_80x24_is_two_panels_with_full_names(theme: str) -> None:
    """R6."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot, theme)
        await command(pilot, "model")
        shown = panels(the_app)
        assert list(shown)[:2] == ["Models", "Details"], list(shown)
        models, details = shown["Models"], shown["Details"]
        assert details.region.y >= models.region.bottom, (models.region, details.region)
        listed = text_in(the_app, models)
        for name, provider in (
            (QWEN, "Local"),
            (AION2, "OpenRouter"),
            (AION3, "OpenRouter"),
            (GEMINI, "OpenRouter"),
        ):
            row = next((r for r in listed.splitlines() if name in r), "")
            assert provider in row, (name, listed)
            assert "…" not in row, row
        assert "4" in listed.splitlines()[0], listed.splitlines()[0]
        for gone in ("Context", "In $/1M", "Out $/1M"):
            assert gone not in listed, (gone, listed)
        said = " ".join(text_in(the_app, details).split())
        for word in ("Ready", "Last test", "Context", "Price", "if it fails", "7 days"):
            assert word in said, (word, said)


@pytest.mark.parametrize("theme", THEMES)
async def test_config_is_providers_and_details(theme: str) -> None:
    """R7."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        shown = panels(the_app)
        assert list(shown) == ["Providers", "Details"], list(shown)
        listed = text_in(the_app, shown["Providers"])
        lines = [line.strip("│╭╮╰╯─ ") for line in listed.splitlines()]
        assert "2 added" in listed.splitlines()[0], listed.splitlines()[0]
        order = [
            next(i for i, line in enumerate(lines) if line.startswith(word))
            for word in ("OpenRouter", "Local", "AVAILABLE TO ADD", "+ Add a provider")
        ]
        assert order == sorted(order), lines
        assert "not added" in listed, listed
        assert "Configured" not in listed
        buttons = [
            b for b in the_app.screen.query(Button) if b.display and b.region.area
        ]
        assert not buttons, [str(b.label) for b in buttons]
        said = " ".join(text_in(the_app, shown["Details"]).split())
        for word in (
            "Key saved",
            "Last check",
            "hidden",
            "Models it gives",
            GEMINI,
            "not tested",
            "Where the key goes",
            "not sent to other providers",
        ):
            assert word in said, (word, said)
        assert shown["Details"].region.x >= shown["Providers"].region.right


@pytest.mark.parametrize("theme", THEMES)
async def test_delegation_switch_sits_outside_any_tint(theme: str) -> None:
    """R8."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot, theme)
        await command(pilot, "delegation")
        shown = panels(the_app)
        assert "Claude Code" in shown, list(shown)
        rows = lines_of(the_app, shown["Claude Code"])
        on_row = next((r for r in rows if " ON " in text_of(r)), None)
        assert on_row is not None, [text_of(r) for r in rows]
        said = span_of(on_row, "ON")
        assert all_in(said, token(theme, "success")), said
        tinted_cells = [c for r in rows for c in r if same_colour(c.bg, tint(theme))]
        assert not tinted_cells, len(tinted_cells)
        grounds = {c.bg for r in rows for c in r}
        assert len(grounds) == 1, grounds
        assert "Delegation is on" in screen_text(the_app)


@pytest.mark.parametrize("key", ["a", "enter"])
async def test_add_a_provider_opens_guided_setup(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7: `a`, which the hint names, and Enter on the add row."""
    ran: list[bool] = []
    monkeypatch.setattr(
        ProvidersScreen, "action_guided_setup", lambda _self: ran.append(True)
    )
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        if key == "enter":
            table = the_app.screen.query_one("#providers", DataTable)
            table.move_cursor(row=table.row_count - 1)
            await settle(pilot)
        await pilot.press(key)
        await settle(pilot)
        assert ran == [True]


async def test_model_t_tests_the_model_under_the_cursor() -> None:
    """R6: `t`, which the hint names."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await pilot.press("down")
        await pilot.press("t")
        await settle(pilot, 16)
        assert ("models", "test", "openrouter", "--json") in backend.calls


async def test_model_k_asks_for_a_new_key_and_not_for_a_server() -> None:
    """R6: `k`, which the hint names."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        screen = the_app.screen
        await pilot.press("k")
        await settle(pilot)
        assert the_app.screen is screen  # the local model has no key
        await pilot.press("down")
        await pilot.press("k")
        await settle(pilot)
        assert isinstance(the_app.screen, KeyScreen)
        await pilot.press("escape")
        await settle(pilot)
        assert the_app.screen is screen


async def test_model_details_say_the_measured_answer_time_only() -> None:
    """R6 and AC33: a time is shown only for a test that recorded one."""
    when = datetime(2026, 12, 4, 9, 12, tzinfo=UTC)
    measured = usage().model_copy(
        update={
            "tests": {
                f"local\t{QWEN}": ModelTuiModelTest(tested_at=when, duration_ms=1200)
            }
        }
    )
    for reading, shown in ((lambda: measured, True), (usage, False)):
        the_app = app(reading=reading)
        async with the_app.run_test(size=(140, 40)) as pilot:
            await start(pilot)
            await command(pilot, "model")
            said = " ".join(text_in(the_app, panels(the_app)["Details"]).split())
            assert ("answered in 1.2 s" in said) is shown, said
            assert "Ready" in said, said


async def test_enter_opens_that_task_even_after_a_newer_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Page 04's "enter open task": the task picked, not the one in its row."""
    shown = usage()
    picked = shown.recent[1]

    def past(title: str, at: datetime | None, answer: str) -> PastTask:
        return PastTask(
            at=at, prompt=title, answer=answer, model=QWEN, ok=True, saved_usd=None
        )

    history = (
        past("a task that arrived since", None, "newer answer"),
        *(past(t.title, t.at, f"answer of {t.title}") for t in shown.recent),
    )
    monkeypatch.setattr(cli_tui, "read_history", lambda: history)
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("down", "down", "enter")
        await settle(pilot, 14)
        assert isinstance(the_app.screen, cli_tui.ResumeScreen), the_app.screen
        said = screen_text(the_app)
    assert f"answer of {picked.title}" in said, said


async def _week(size: tuple[int, int], shown: ModelTuiUsage) -> str:
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        return text_in(the_app, panels(the_app)["Last 7 days"])


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_the_tallest_bar_is_the_best_day(size: tuple[int, int]) -> None:
    """Page 05: seven bars, as high as what each day saved."""
    shown = usage()
    said = await _week(size, shown)
    lines = said.splitlines()
    labels = next(line for line in lines if "Sat" in line and "Fri" in line)
    heights = {}
    for day in shown.days:
        name = f"{day.day:%a}"
        at = labels.index(name) + 1
        heights[name] = sum(line[at : at + 1] == "█" for line in lines)
    best = max(shown.days, key=lambda d: d.saved_usd or 0)
    least = min(shown.days, key=lambda d: d.saved_usd or 0)
    assert heights[f"{best.day:%a}"] == max(heights.values()), heights
    assert heights[f"{least.day:%a}"] == min(heights.values()), heights
    assert len(set(heights.values())) >= 5, heights


async def test_no_chart_when_a_day_has_no_measured_saving() -> None:
    """A missing figure is said, never drawn as a zero bar."""
    shown = usage()
    days = list(shown.days)
    days[2] = days[2].model_copy(update={"saved_usd": None})
    said = await _week((140, 40), shown.model_copy(update={"days": tuple(days)}))
    assert "Not measured" in said, said
    assert "█" not in said, said
    assert "42 tasks delegated" in said, said
