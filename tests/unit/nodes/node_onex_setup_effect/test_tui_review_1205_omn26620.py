"""OMN-26620: the onex TUI review of 2026-12-05 (screenshots from a test Mac).

Failure modes:
  R3  typing the start of a command ("/de") leaves another command that merely
      contains the letters ("/model") selected first.
  R4  a past task's ✓ and ✗ are drawn in the plain text colour, not green and red.
  R5  an open past task shows no tab as open.
  R6  a task's answer shows its markdown as typed: code fences and ** markers.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from textual.color import Color
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    app,
    command,
    screen_text,
    settle,
    start,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    screen_cells,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Last-Model", models=3, delegation="hook")


async def _first_after_typing(typed: str) -> str:
    the_app = OnexTui(load_status=_ready)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await pilot.press("slash", *typed)
        await settle(pilot)
        palette = the_app.query_one("#palette", OptionList)
        return f"/{palette.get_option_at_index(palette.highlighted).id}"


@pytest.mark.parametrize(
    ("typed", "first"),
    [
        ("de", "/delegation"),
        ("mo", "/model"),
        ("da", "/dashboard"),
    ],  # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only).
)
async def test_the_command_that_starts_with_the_typed_letters_comes_first(
    typed: str, first: str
) -> None:
    """R3."""
    assert await _first_after_typing(typed) == first


def _history() -> tuple[PastTask, ...]:
    def past(title: str, ok: bool, answer: str, minute: int) -> PastTask:
        return PastTask(
            at=datetime(2026, 12, 5, 9, minute, tzinfo=UTC),
            prompt=title,
            answer=answer,
            model=QWEN,
            ok=ok,
            saved_usd=None,
        )

    fenced = "```python\nprint(num % 2)\n```\n\n**Example Output:**\n```\n7 is Odd\n```"
    return (
        past("write 1k lines about AI?", False, "", 46),
        past("Python code for even odd", True, fenced, 40),
    )


def _colour(the_app: OnexTui, role: str) -> str:
    return Color.parse(the_app.theme_variables[role]).hex6.lower()


def _near(found: str | None, wanted: str) -> bool:
    """The same colour, give or take the theme's rounding of one step a channel."""
    if not found:
        return False
    a, b = Color.parse(found), Color.parse(wanted)
    return max(abs(a.r - b.r), abs(a.g - b.g), abs(a.b - b.b)) <= 2


async def test_past_task_marks_are_green_and_red(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R4."""
    monkeypatch.setattr(cli_tui, "read_history", _history)
    the_app = app(reading=usage)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        await settle(pilot, 14)
        found = {
            cell.char: (cell.fg or "").lower()
            for row in screen_cells(the_app)
            for cell in row
            if cell.char in "✓✗"
        }
        success, error = _colour(the_app, "success"), _colour(the_app, "error")
    assert _near(found.get("✓"), success), (found, success)
    assert _near(found.get("✗"), error), (found, error)


async def test_an_open_past_task_keeps_delegation_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5, R6."""
    monkeypatch.setattr(cli_tui, "read_history", _history)
    the_app = app(reading=usage)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        await settle(pilot, 14)
        await pilot.press("down", "enter")
        await settle(pilot, 14)
        assert isinstance(the_app.screen, cli_tui.ResumeScreen), the_app.screen
        assert the_app.screen.query_one("#tab-delegation").has_class("-open")
        said = screen_text(the_app)
    assert "print(num % 2)" in said, said
    assert "Example Output:" in said, said
    assert "```" not in said, said
    assert "**" not in said, said
