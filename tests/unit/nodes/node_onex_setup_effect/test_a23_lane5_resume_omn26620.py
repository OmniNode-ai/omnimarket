# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 41 (AC153): /resume with no history says so
inside its panel, and shows no search box until there is something to search.

Failure modes:
  R41a  the empty sentence is drawn outside the panel, under an empty frame.
  R41b  "Type to search" shows when there is nothing to search.
  R41c  with past tasks, the search box is gone.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_text,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZES = [(80, 24), (120, 34), (200, 50)]
EMPTY = (
    "No past tasks yet. Run a task here, or use Claude Code with delegation on;"
    " each one shows here."
)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("theme", ["onex-dark", "onex-light", "ansi-dark"])
async def test_empty_history_is_said_inside_the_panel(
    size: tuple[int, int], theme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R41a, R41b."""
    monkeypatch.setattr(cli_tui, "read_history", lambda: ())
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "resume")
        panel = one(the_app, "#rpanel")
        inside = " ".join(text_in(the_app, panel).replace("│", " ").split())
        assert EMPTY in inside, inside
        assert "Type to search" not in screen_text(the_app)
        assert not one(the_app, "#resume-search").display
        assert the_app.screen.focused is not one(the_app, "#resume-search")
        # Nothing of the page is drawn between the panel and the key line.
        lines = screen_text(the_app).splitlines()
        hint_y = one(the_app, "#hint").region.y
        between = [ln for ln in lines[panel.region.bottom : hint_y] if ln.strip()]
        assert not between, between


async def test_search_shows_once_there_are_past_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R41c."""
    task = PastTask(
        at=datetime(2026, 12, 4, 9, 0, tzinfo=UTC),
        prompt="explain a regex",
        answer="done",
        model="Qwen3.8-27B",
        ok=True,
        saved_usd=None,
    )
    monkeypatch.setattr(cli_tui, "read_history", lambda: (task,))
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        assert one(the_app, "#resume-search").display
        assert "Type to search" in screen_text(the_app)
        assert "No past tasks yet" not in screen_text(the_app)
