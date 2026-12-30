# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 29, AC180 and AC181: a finished task's card shows the time
the person waited, not the last model call's.

Failure modes:
  T1  a local task that took 8.7 s, whose last model call took 4 ms, reads 0.0 s.
  T2  a cloud task's card reads the gateway's own latency.
  T3  the machine's clock is changed while the task runs and moves the figure.
"""

from __future__ import annotations

import json
import time as real_time
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _log_text,
    _Runner,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _ready,
)

pytestmark = pytest.mark.unit

_WAITED = 8.7
_LOCAL = json.dumps(
    {
        "run_id": "bee0650e-971a-4a0a-bdcf-0127732d054a",
        "result": {
            "response": "The local answer.",
            "model_name": "local-model-q",
            "metrics": {"cost_usd": 0.0, "total_tokens": 285, "latency_ms": 4},
        },
    }
)
_CLOUD = json.dumps(
    {
        "workflow_id": "7f3c9a11-0000-4000-8000-000000000001",
        "status": "completed",
        "task_type": "summarization",
        "response": "The cloud answer.",
        "model": "cloud-model-q",
        "total_tokens": 412,
        "latency_ms": 4100,
        "environment": "dev",
    }
)


class _Clock:
    """``time`` for cli_tui alone: it stands still until a task moves it."""

    def __init__(self) -> None:
        self._monotonic = real_time.monotonic()
        self._wall = real_time.time()

    def monotonic(self) -> float:
        return self._monotonic

    def time(self) -> float:
        return self._wall

    def __getattr__(self, name: str) -> object:
        return getattr(real_time, name)

    def task_ran(self) -> None:
        self._monotonic += _WAITED
        self._wall += _WAITED - 3600  # T3: set back an hour meanwhile


class _TimedRunner(_Runner):
    """Answers a task after ``_WAITED`` seconds of the stand-in clock."""

    def __init__(self, clock: _Clock, captured: str) -> None:
        super().__init__([], captured=captured + "\n")
        self._clock = clock

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if "delegate" in argv[:2]:
            self._clock.task_ran()
        return await super().capture(argv, stdin)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(cli_tui, "time", clock)
    return clock


async def _finish(runner: _Runner, *, cloud: bool) -> tuple[str, str]:
    """Send a task with Enter; the card as it is drawn, and as it is copied."""
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        if cloud:
            await pilot.press("shift+tab")
        for key in "hello":
            await pilot.press(key)
        await pilot.press("enter")
        await sup.settle(pilot)
        return sup.screen_text(app), _log_text(app)


async def test_ac180_a_local_card_shows_the_time_waited(clock: _Clock) -> None:
    """T1, T3."""
    drawn, copied = await _finish(_TimedRunner(clock, _LOCAL), cloud=False)
    assert "The local answer." in drawn, drawn
    for card in (drawn, copied):
        assert "8.7 s" in card, card
        assert "0.0 s" not in card, card


async def test_ac181_a_cloud_card_shows_the_time_waited(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T2, T3."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    _ready(tmp_path)
    drawn, copied = await _finish(_TimedRunner(clock, _CLOUD), cloud=True)
    assert "The cloud answer." in drawn, drawn
    for card in (drawn, copied):
        assert "8.7 s" in card, card
        assert "4.1 s" not in card, card
