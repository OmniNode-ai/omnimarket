"""OMN-26620: the status line at 80 columns after a task (end-to-end pass
2026-11-26): it read "... last run Qwen3.8-27B $0.0000 · run" and stopped
mid-part, because the last run was added whether it fitted or not.

  S1  a part of the status line is cut instead of shortened or left out.
  S2  a paused Claude Code hook crowds what the bar says after a task off it.
      Amended 2026-12-24 (OMN-26620 AC219): that is the key that copies the answer.
      The task's own line has the model and the cost, and stays on the screen.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_lines, settle
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _DELEGATED,
    _app,
    _root,
    _Runner,
)

pytestmark = pytest.mark.timeout(60)

_SHORT = "last run Qwen3.8-27B on a-long-server-name:8000 $0.0000"
_LAST = f"{_SHORT} · run f2cdecb0"


@pytest.mark.parametrize("width", [80, 100, 160])
async def test_the_last_run_shows_whole_shortened_or_not_at_all(width: int) -> None:
    """S1."""
    app = _app(_Runner([]))
    async with app.run_test(size=(width, 30)) as pilot:
        for _ in range(4):
            await pilot.pause()
        app._last_run = _LAST
        app._last_run_short = _SHORT
        app._render_status()
        await pilot.pause()
        status = app._main().query_one("#status")
        line = str(status.render())
        assert len(line) <= width - 2, (len(line), line)
        # whole, or without the run id, or not at all; never cut mid-part
        assert (
            _LAST in line
            or (_SHORT in line and "f2cdecb0" not in line)
            or "last run" not in line
        ), line
        if width >= 160:
            assert _LAST in line, line


@pytest.mark.parametrize("first", ["Qwen3.8-27B", None], ids=["named-first", "auto"])
async def test_paused_home_bar_keeps_last_cost_at_80_columns(first: str | None) -> None:
    """S2. The measured zero stands on the line of the task that just ended."""

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=first, models=2, delegation="hook", hooks={"prompt_hook": "paused"}
        )

    app = OnexTui(
        root=_root, runner=_Runner([], captured=_DELEGATED), load_status=status
    )
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        await pilot.press(*"hello", "enter")
        await settle(pilot)
        *shown, bar = screen_lines(app)
        assert (f"{first} first" if first else "Auto · 2 models") in bar
        assert "Claude Code delegation on · paused" in bar
        assert "ctrl+y copy" in bar
        (task,) = (line for line in shown if "✓ Done" in line)
        assert "$0.0000" in task


@pytest.mark.parametrize(
    "model",
    [
        "lmstudio-community/Qwen2.5-Coder-32B-Instruct-GGUF",
        "registry/" + "界" * 60,
    ],
)
async def test_long_first_model_leaves_room_for_delegation(model: str) -> None:
    """At 80 columns the first model may shorten, but the hook state must fit."""

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=model,
            models=1,
            first_url="http://127.0.0.1:8000",
            delegation="hook",
            hooks={"prompt_hook": "paused"},
        )

    app = OnexTui(root=_root, runner=_Runner([]), load_status=status)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        bar = screen_lines(app)[-1]
        assert "Claude Code delegation on · paused" in bar
        assert model.split("/")[-1][:6] in bar
        assert "first" in bar
        await pilot.resize_terminal(220, 40)
        await settle(pilot)
        assert f"{model} on 127.0.0.1:8000 first" in screen_lines(app)[-1]
