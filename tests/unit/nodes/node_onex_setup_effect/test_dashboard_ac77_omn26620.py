# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dashboard (OMN-26620 AC77). The operator asked for "By model" and for the
whole sentence explaining what delegation saved.

Failure modes:
  D1  model totals are missing, incomplete or stale after refresh.
  D2  the savings explanation is clipped or the narrow window loses its chart.
  D3  unavailable usage leaves empty panels or gives the wrong recovery key.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiModelUse,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    no_usage,
    offline,
    panels,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    lines_of,
    span_of,
    text_of,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SAVED = "Saved = what Claude would have cost, minus what your models cost."


async def test_dashboard_by_model() -> None:
    """D1. Two days of the same model count once, including measured zero."""
    first = ModelTuiModelUse(
        model="model-one", tasks=3, spent_usd=Decimal(0), saved_usd=Decimal(".30")
    )
    second = ModelTuiModelUse(
        model="model-two", tasks=2, spent_usd=Decimal(".20"), saved_usd=Decimal(".40")
    )
    shown = usage()
    days = tuple(
        day.model_copy(update={"by_model": (first, second), "tasks": 5})
        for day in shown.days[:2]
    )
    shown = shown.model_copy(update={"days": days})
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        assert "By model" in panels(the_app)
        rows = screen_lines(the_app)
        one = next(row for row in rows if "model-one" in row)
        two = next(row for row in rows if "model-two" in row)
        assert "model-one 6 tasks $0.00 spent $0.60 saved" in " ".join(one.split())
        assert "model-two 4 tasks $0.40 spent $0.80 saved" in " ".join(two.split())
        assert one.index("$0.00") == two.index("$0.40")
        shown = shown.model_copy(update={"days": days[:1]})
        await pilot.press("r")
        await settle(pilot)
        assert "model-one 3 tasks $0.00 spent $0.30 saved" in " ".join(
            screen_text(the_app).split()
        )

        unknown = first.model_copy(update={"saved_usd": None})
        partial = days[0].model_copy(update={"by_model": (unknown, second)})
        shown = shown.model_copy(update={"days": (partial,)})
        await pilot.press("r")
        await settle(pilot)
        assert "model-one 3 tasks $0.00 spent Not measured saved" in " ".join(
            screen_text(the_app).split()
        )


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_saved_sentence_whole(size: tuple[int, int]) -> None:
    """D2. Both cards share a row and the entire sentence follows the chart."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        local = the_app.screen.query_one("#local-panel").region
        cloud = the_app.screen.query_one("#cloud-panel").region
        assert cloud.y == local.y
        assert cloud.x == local.right + 1
        assert cloud.width * 2 < local.width
        week = panels(the_app)["Last 7 days"]
        if size == (80, 24):
            await pilot.press("pagedown")
        await settle(pilot)
        said = text_in(the_app, week)
        assert "█" in said
        assert SAVED in said
        assert said.index(SAVED) > said.rindex("█")
        assert screen_lines(the_app)[-1].rstrip().endswith("esc back · ? keys")
        if size == (80, 24):
            await pilot.press("end")
            await settle(pilot)
        assert "Qwen3.8-27B" in text_in(the_app, panels(the_app)["By model"])


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_dashboard_unreadable_says_why(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3. A stopped dashboard with no readings gives one amber fix."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    backend = Backend(
        by_command={**replies(), ("dashboard", "status"): '{"status":"unavailable"}'}
    )
    the_app = app(backend, reading=no_usage)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        message = "● Your usage couldn't be read: the local dashboard is stopped. Press s to start it."
        assert message in " ".join(
            " ".join(line.strip(" │") for line in screen_lines(the_app)).split()
        )
        assert "By model" not in panels(the_app)
        note = the_app.screen.query_one("#usage-problem")
        row = next(
            row for row in lines_of(the_app, note) if "Your usage" in text_of(row)
        )
        assert all_in(span_of(row, "Your usage"), token(the_app.theme, "warning"))
