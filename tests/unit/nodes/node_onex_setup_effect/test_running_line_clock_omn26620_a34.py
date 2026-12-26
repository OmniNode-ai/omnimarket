# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seconds and the moving sign of the line above the prompt (OMN-26620 AC197, AC11).

Failure modes, listed before the code:
  C1  the seconds stand still, run too fast, or begin at something else than the task.
  C2  a terminal that cannot show the braille signs gets them all the same, or a sign that
      does not move.
"""

from __future__ import annotations

import re
import time

import pytest

from omnimarket.handlers.run_progress import RunProgress
from omnimarket.nodes.node_onex_setup_effect import tui_base
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_running_line_omn26620_a30 import (
    MODEL,
    _ended,
    _line,
    _running,
    _Tells,
    _told,
    _tui,
)

pytestmark = pytest.mark.unit


async def test_ac197_the_seconds_are_those_since_the_task_began() -> None:
    """C1."""
    runner = _Tells()
    the_app = _tui(runner)

    def seconds() -> int:
        found = re.search(r"… (\d+)s · ", _line(the_app))
        assert found, _line(the_app)
        return int(found[1])

    async with the_app.run_test(size=(130, 38)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("asking", MODEL))
        for since in (0.0, 100.0):
            the_app._task_started = time.monotonic() - since
            for _ in range(3):
                await pilot.pause(1)
                passed = time.monotonic() - the_app._task_started
                assert passed - 2 <= seconds() <= passed
        await _ended(pilot, the_app, runner)


async def test_ac11_a_terminal_without_braille_gets_plain_signs_that_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C2."""
    monkeypatch.setattr(tui_base, "_braille_supported", lambda: False)
    runner = _Tells()
    the_app = _tui(runner)
    seen = set()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _running(pilot, runner)
        for _ in range(60):
            await pilot.pause(0.05)
            seen.add(_line(the_app).strip()[0])
        await _ended(pilot, the_app, runner)
    assert seen <= set("|/-\\"), seen
    assert len(seen) >= 3, seen
    assert not seen & set("".join(tui_design().spinner.frames))
