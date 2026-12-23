"""OMN-26620: the onex TUI review of 2026-12-05 (screenshots from a test Mac).

Failure modes:
  R1  an answer onex refused in a Claude Code session, which Claude then answered,
      is not counted or shown as handed to Claude ("0 Failed → Claude" beside two
      failed rows).
  R2  a refused answer from a terminal run (no Claude Code session) is counted as
      handed to Claude.
  R3  typing the start of a command ("/de") leaves another command that merely
      contains the letters ("/model") selected first.
  R4  a past task's ✓ and ✗ are drawn in the plain text colour, not green and red.
  R5  a task opened from Delegation shows no tab as open.
  R6  a task's answer shows its markdown as typed: code fences and ** markers.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from textual.color import Color
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui, cli_usage
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask, read_history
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

_DAY = date(2026, 12, 5)
_SESSION = "session:d9db85c4-a6d7-44f6-9b75-ec1f27ebea4d"
_TERMINAL = "unattributed:a-test-mac.local"


def _store(tmp_path: Path) -> Path:
    db = tmp_path / "delegation.sqlite"
    with sqlite3.connect(db) as con:
        con.execute(
            "create table delegation_events (created_at text, prompt_text text,"
            " response_text text, model_name text, terminal_failure_cause text,"
            " modelled_savings_usd real, savings_measurement text, cost_usd real,"
            " delegated_by text, caller_lane text, data_source text)"
        )
        rows = [
            ("09:02", "What is AI?", None, _SESSION),
            ("09:03", "2+2", None, _SESSION),
            ("09:04", "Python code for even odd", None, _SESSION),
            (
                "09:05",
                "What happened with Nvidia CEO?",
                "quality_gate_refused",
                _SESSION,
            ),
            ("09:16", "write 1k lines about AI?", "quality_gate_refused", _SESSION),
            ("09:20", "a terminal run", "quality_gate_refused", _TERMINAL),
        ]
        con.executemany(
            "insert into delegation_events values (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    f"{_DAY.isoformat()}T{at}:00+00:00",
                    prompt,
                    "an answer",
                    QWEN,
                    cause,
                    None,
                    None,
                    None,
                    "delegate-skill-orchestrator",
                    lane,
                    "real",
                )
                for at, prompt, cause, lane in rows
            ],
        )
    return db


def test_refused_in_claude_code_counts_as_handed_to_claude(tmp_path: Path) -> None:
    """R1, R2: today's pair and each row's flag."""
    db = _store(tmp_path)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 31): the day starts at a
    # local midnight (here UTC); the third number is the failures: the terminal
    # run that was refused and did not go back to Claude. Amended 2026-12-23
    # (Amendment 30, AC188): the fourth is the handoffs that no model was asked.
    assert cli_usage._today(db, datetime(*_DAY.timetuple()[:3], tzinfo=UTC)) == (
        3,
        2,
        1,
        0,
    )
    flags = {task.title: task.returned_to_claude for task in read_history(db)}
    assert flags["What happened with Nvidia CEO?"] is True
    assert flags["write 1k lines about AI?"] is True
    assert flags["a terminal run"] is False
    assert flags["2+2"] is False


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


async def test_a_task_opened_from_delegation_keeps_delegation_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5, R6."""
    monkeypatch.setattr(cli_tui, "read_history", _history)
    shown = usage()
    the_app = app(reading=lambda: shown)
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
