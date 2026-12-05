# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator asked to show which model is tried first (OMN-26620 AC76).

Failure modes:
  D1  Claude Code names a stale pick or gives no way to reach Models.
  D2  a task loses its outcome, or savings appear as its cost.
  D3  routing and seven-day figures squeeze Today and recent tasks.
  D4  the restart note squeezes out the scrollable task list at 80x24.
  D5  Today loses its one-line share bar at 80x24.
"""

from __future__ import annotations

import json

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    app,
    command,
    model_entry,
    offline,
    panels,
    screen_lines,
    screen_text,
    selection,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_guard_omn26620 import (
    _Store,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]
SIZES = [(120, 34), (80, 24)]


@pytest.mark.parametrize("size", SIZES)
async def test_delegation_names_first_model(size: tuple[int, int]) -> None:
    """D1. The router can skip a model that is still the saved pick."""
    shown = usage().model_copy(update={"order": (GEMINI,)})
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        panel = text_in(the_app, panels(the_app)["Claude Code"])
        assert "Tasks try gemini-3-flash first." in panel, panel
        assert "Models ▸" in panel
        none_ready = selection().model_copy(
            update={"entries": (model_entry(GEMINI, status="failed"),)}
        )
        the_app.screen.selection_read(none_ready)
        await settle(pilot)
        # AC86 uses one warning for both a failed selection and an empty setup.
        warning = text_in(the_app, the_app.screen.query_one("#dnote"))
        assert (
            " ".join(warning.split())
            == "No model can run tasks yet. Add a provider on the Providers tab."
        )
        await pilot.click("#deleg-models")
        await settle(pilot)
        assert the_app.screen.TAB == "model"


@pytest.mark.parametrize("size", SIZES)
async def test_task_outcome_words(size: tuple[int, int]) -> None:
    """D2. Only terminal outcomes are available in the history."""
    shown = usage()
    done, failed, longer = shown.recent[:3]
    title = "Preserve the entire task description across wrapped lines through the final word"
    shown = shown.model_copy(
        update={
            "recent": (
                done,
                failed.model_copy(update={"ok": False}),
                longer.model_copy(update={"title": title}),
            )
        }
    )
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        rows = the_app.screen.query_one("#recent")
        rows.focus()
        status_columns = set()
        for index, task in enumerate(shown.recent[:2]):
            rows.highlighted = index
            await settle(pilot)
            words = text_in(the_app, rows)
            assert task.title in words, words
            task_line = next(line for line in words.splitlines() if task.title in line)
            task_line = task_line[: rows.scrollable_content_region.width]
            outcome = "Done" if task.ok else "Failed"
            assert task_line.rstrip().endswith(outcome), task_line
            status_columns.add(task_line.index(outcome))
            # 2026-12-05: each outcome carries its own mark, nothing else.
            assert ("✓ Done" if task.ok else "✗ Failed") in task_line, task_line
            assert all(mark not in task_line for mark in ("●", "Unmeasured"))
            assert "Running" not in words
            assert "→ Claude" not in words
            assert f"${task.saved_usd:.2f}" not in words
        assert len(status_columns) == 1
        rows.highlighted = 2
        await settle(pilot)
        wrapped = text_in(the_app, rows)
        assert "Preserve the entire" in wrapped, wrapped
        # On a short screen the continuation of a long row is scrollable.
        rows.scroll_end(animate=False)
        await settle(pilot)
        continuation = text_in(the_app, rows)
        assert "word" in continuation.split(), continuation
        assert "…" not in wrapped + continuation


@pytest.mark.parametrize("size", SIZES)
async def test_no_seven_days_on_delegation(size: tuple[int, int]) -> None:
    """D3. Recent tasks span the summary panels, above the final hint."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        cards = panels(the_app)
        assert set(cards) == {"Claude Code", "Today", "Recent tasks"}
        assert "Last 7 days" not in screen_text(the_app)
        today = text_in(the_app, cards["Today"])
        # AC76 uses the same handoff label in Today and Recent tasks.
        for phrase in (
            "8 by your models",
            "5 back to Claude",
            "$0.79 saved",
            "$0.08 spent",
        ):
            assert phrase in today, today
        recent = cards["Recent tasks"].region
        assert recent.x == cards["Claude Code"].region.x
        assert recent.right == cards["Today"].region.right == size[0]
        assert recent.y == cards["Today"].region.bottom + 1
        assert recent.bottom == size[1] - 2
        for card in cards.values():
            assert card.styles.padding == (1, 2, 1, 2)
        assert screen_lines(the_app)[-1].rstrip().endswith("esc back · ? keys")


async def test_compact_recent_tasks_scroll_after_switching(monkeypatch):
    restart = "Restart Claude Code, or run /reload-plugins, to apply this."
    store = _Store(selection().entries, enabled=True)
    for state, skill in (("on", "enabled"), ("off", "disabled")):
        store._by_command[("delegation", state)] = json.dumps(
            {"status": state, "skill": skill, "restart_note": restart}
        )
    the_app = store.make_app()
    load_status = the_app._load_status

    async def current_status():
        status = await load_status()
        return status.model_copy(
            update={
                "hooks": {
                    **status.hooks,
                    "skill": "enabled" if store.enabled else "disabled",
                    "automatic_hook": "on" if store.enabled else "off",
                    # As the real status reads: the panel's plugin line.
                    "plugin": "on" if store.enabled else "off",
                }
            }
        )

    the_app._load_status = current_status
    # Keep transient toasts out of the compositor sample.
    monkeypatch.setattr(the_app, "notify", lambda *_a, **_kw: None)
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        for state in ("open", "off", "on"):
            if state != "open":
                await pilot.press("space")
                await settle(pilot, 18)
                assert store.enabled is (state == "on")
                assert restart == " ".join(
                    text_in(the_app, the_app.screen.query_one("#dnote")).split()
                )
            frame = screen_text(the_app)
            assert "Recent tasks" in frame
            assert usage().recent[0].title in frame, frame
        await pilot.press("pagedown", "pagedown", "pagedown")
        await settle(pilot)
        assert "Models ▸" in screen_text(the_app), screen_text(the_app)
        assert the_app.screen.query_one("#dsays").scroll_y > 0
        await pilot.press("pageup", "down", "end")
        await settle(pilot)
        assert usage().recent[-1].title in screen_text(the_app)
        assert the_app.screen.query_one("#recent").scroll_y > 0


async def test_compact_today_draws_one_share_bar():
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        summary = the_app.screen.query_one("#today-sum")
        width = summary.content_size.width
        lines = text_in(the_app, summary).splitlines()
        # 2026-12-05: one full-width bar, yours and Claude's in two colours.
        assert [line.strip() for line in lines if "━" in line] == ["━" * width]
