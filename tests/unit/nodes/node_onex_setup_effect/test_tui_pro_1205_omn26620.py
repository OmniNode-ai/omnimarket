# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cleaner onex TUI on every page (operator 2026-12-05: "build fully great cli").

Failure modes, each with a case below:
  Q1  Providers repeats "enter to add a key" on every row you can add, eight
      identical lines; only the highlighted row needs it.
  Q2  an answer's headings are centred, underlined and magenta (Rich's
      defaults), so a model's answer looks unlike the rest of the TUI.
  Q7  Models' table heading sits on a grey band that no other table has.
  Q9  the local dashboard panel and the Cloud panel beside it end on
      different rows.
"""

from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    AnswerMarkdown,
    ModelTuiSelection,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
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


async def _dashboard(pilot) -> None:
    await start(pilot)
    await command(pilot, "dashboard")
    await settle(pilot, 30)


async def _models(pilot) -> None:
    await start(pilot)
    await command(pilot, "model")
    await settle(pilot, 12)


def _local_app():
    local = model_entry("Qwen4-35B-A3B", provider="local", url=_ADDRESS)
    return app(
        Backend(),
        chosen=lambda: ModelTuiSelection(
            entries=(local,), first=("local", "Qwen4-35B-A3B"), first_url=_ADDRESS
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
    the_app = app()
    async with the_app.run_test(size=(180, 46)) as pilot:
        await _dashboard(pilot)
        local = the_app.screen.query_one("#local-panel").region
        cloud = the_app.screen.query_one("#cloud-panel").region
    assert local.bottom == cloud.bottom, (local, cloud)
