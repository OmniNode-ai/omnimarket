# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cleaner onex TUI on every page (operator 2026-12-05: "build fully great cli").

Failure modes, each with a case below:
  Q1  Providers repeats "enter to add a key" on every row you can add, eight
      identical lines; only the highlighted row needs it.
  Q2  an answer's headings are centred, underlined and magenta (Rich's
      defaults), so a model's answer looks unlike the rest of the TUI.
  Q3  Delegation's answer runs straight on from the task list with nothing to
      tell the two apart.
  Q4  the week chart writes a bold "0" over every empty day, louder than the
      days that had tasks (the figure stays, as AC77 R8 asks; it is quiet).
  Q5  Last 7 days stretches to fill the window, a block of empty rows above
      By model.
  Q7  Models' table heading sits on a grey band that no other table has.
  Q9  the local dashboard panel and the Cloud panel beside it end on
      different rows.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from io import StringIO

import pytest
from rich.console import Console
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    AnswerMarkdown,
    ModelTuiSelection,
)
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

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_HOST = "model-server-01.lab.example.com:8112"
_ADDRESS = f"http://{_HOST}"
_TASKS = (  # minute, title, ok, back to Claude, answer
    (
        46,
        "write 1k lines about AI?",
        False,
        True,
        "# Big title\n\n## Part one\n\nText.",
    ),
    (40, "Python code for even odd", True, False, "print('Even')"),
)


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 5, 14, minute, tzinfo=UTC)


def _usage() -> ModelTuiUsage:
    earlier = [date(2026, 11, 29), date(2026, 11, 30)]
    earlier += [date(2026, 12, d) for d in range(1, 5)]
    days = (
        *(ModelTuiDay(day=d, tasks=0, tokens=0) for d in earlier),
        ModelTuiDay(
            day=date(2026, 12, 5),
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
        order=(QWEN,), days=days, recent=recent, handled_today=1, kept_today=1
    )


@pytest.fixture
def history(monkeypatch: pytest.MonkeyPatch) -> None:
    past = tuple(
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
    monkeypatch.setattr(cli_tui, "read_history", lambda *_: past)


async def test_only_the_highlighted_provider_says_what_enter_does() -> None:
    """Q1."""
    the_app = app()
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await settle(pilot, 12)
        lines = screen_text(the_app).splitlines()
    told = [line for line in lines if "enter to add" in line]
    assert len(told) <= 1, told


def test_answer_headings_sit_at_the_left_without_underline_or_magenta() -> None:
    """Q2."""
    console = Console(file=StringIO(), width=60, color_system="truecolor")
    lines = console.render_lines(AnswerMarkdown("# Big title\n\n## Part one\n\nText."))
    for line in lines:
        said = "".join(s.text for s in line)
        if said.strip() in ("Big title", "Part one"):
            assert said == said.lstrip(), repr(said)
            for seg in line:
                if seg.text.strip() and seg.style:
                    assert not seg.style.underline, (said, seg.style)
                    name = seg.style.color.name if seg.style.color else ""
                    assert "magenta" not in name, (said, seg.style)


async def test_a_line_parts_the_task_list_from_the_answer(history) -> None:
    """Q3."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await settle(pilot, 20)
        lines = screen_text(the_app).splitlines()
    last = max(i for i, line in enumerate(lines) if "Python code for even odd" in line)
    head = next(
        i for i, line in enumerate(lines) if i > last and "write 1k lines" in line
    )
    between = [line.strip(" │").strip() for line in lines[last + 1 : head]]
    assert any(part and set(part) == {"─"} for part in between), between


async def _dashboard(pilot) -> None:
    await start(pilot)
    await command(pilot, "dashboard")
    await settle(pilot, 30)


async def test_an_empty_day_is_a_faint_line_not_a_zero() -> None:
    """Q4."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _dashboard(pilot)
        chart = the_app.screen.query_one("#week-chart").render()
    zeros = [
        span
        for span in chart.spans
        if chart.plain[span.start : span.end].strip() == "0"
    ]
    assert len(zeros) == 6, chart.plain
    assert not any("bold" in str(span.style) for span in zeros), zeros
    assert "▁" in chart.plain, chart.plain


async def test_the_week_panel_is_as_tall_as_what_it_shows() -> None:
    """Q5."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _dashboard(pilot)
        week = the_app.screen.query_one("#week-panel").region
        by_model = the_app.screen.query_one("#by-model").region
        tiles = the_app.screen.query_one("#week-tiles")
        # 2026-12-05: from 40 rows the panel also holds the tiles above the chart.
        extra = tiles.outer_size.height if tiles.display else 0
    assert week.height <= 15 + extra, week
    assert by_model.y - week.bottom <= 1, (week, by_model)


async def _models(pilot) -> None:
    await start(pilot)
    await command(pilot, "model")
    await settle(pilot, 12)


def _local_app():
    local = model_entry("Local-4-35B-A3B", provider="local", url=_ADDRESS)
    return app(
        Backend(),
        chosen=lambda: ModelTuiSelection(
            entries=(local,), first=("local", "Local-4-35B-A3B"), first_url=_ADDRESS
        ),
    )


async def test_the_models_heading_has_no_band() -> None:
    """Q7."""
    the_app = _local_app()
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _models(pilot)
        rows = screen_cells(the_app)
        text = ["".join(c.char for c in row) for row in rows]
    at = next(i for i, line in enumerate(text) if "Price" in line and "Model" in line)
    x = text[at].index("Model")
    page = Color.parse(the_app.current_theme.background).hex.lower()
    assert (rows[at][x].bg or "").lower() == page, (rows[at][x], page)


async def test_the_top_dashboard_panels_end_on_one_row() -> None:
    """Q9."""
    the_app = app(reading=_usage)
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _dashboard(pilot)
        local = the_app.screen.query_one("#local-panel").region
        cloud = the_app.screen.query_one("#cloud-panel").region
    assert local.bottom == cloud.bottom, (local, cloud)
