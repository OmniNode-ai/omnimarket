# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC17 (OMN-26620): Start on the Dashboard tab shows its state at once.

Real-terminal pass, 2026-11-29, empty HOME: after s the title row kept
"○ Stopped" for the whole start (about 3 s) and the note said only "working…".
A later pass found the failure line reached the note only after the setup was
read again (several seconds), so the note kept saying it was starting after
the start had failed.

Failure modes:
  D1  in the first refresh after s, the state beside the title is not the
      dashboard's starting state from tui_design.yaml.
  D2  in the first refresh after s, the note is not the dashboard's starting
      note from tui_design.yaml.
  D3  once the start fails, the note is not the plain failure line, or the
      state still says it is starting, while the setup is still being read.
  D4  the start command raises (an OSError): the state stays on the starting
      state instead of the stopped one, beside the tab's problem line.
  D5  the start succeeds while the setup read after it is slow: the state says
      running but the note still says it is starting.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    ModelTuiStatus,
    OnexTui,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _type

pytestmark = pytest.mark.timeout(60)

_STOPPED = json.dumps({"status": "success", "evidence": {}})
_FAILED = json.dumps({"status": "failure", "fix": "port 40627 is in use"})


class _SlowFailingStart(HandlerOnexCommand):
    """The state reads as stopped at once; a start waits 2 s, then fails; once
    a start has run, reading the setup takes 3 s, as it does on a real machine."""

    def __init__(self) -> None:
        super().__init__()
        self.started = 0

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("dashboard", "start"):
            self.started += 1
            await asyncio.sleep(2.0)
            return 1, _FAILED, ""
        if argv[:2] == ("dashboard", "status"):
            return 0, _STOPPED, ""
        if argv[:1] == ("models",) and self.started:
            await asyncio.sleep(3.0)
        return 0, "{}", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        emit("{}")
        return 0


async def _ready() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", models=3)


def _shown(app: OnexTui) -> tuple[str, str]:
    screen = app.screen
    return (
        str(screen.query_one("#bstate").render()),
        str(screen.query_one("#bnote").render()),
    )


@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
async def test_start_shows_its_starting_state_at_once(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """D1, D2, D3."""
    words = tui_design().dashboard
    starting_state = words.state_starting.format(dot_reading=words.dot_reading)
    stopped_state = words.state_stopped.format(dot_off=words.dot_off)
    runner = _SlowFailingStart()
    monkeypatch.setattr(cli_tui, "HandlerOnexCommand", lambda: runner)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        for _ in range(6):
            await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        assert _shown(app)[0] == stopped_state, "the control: read as stopped"
        await pilot.press("s")
        await pilot.pause()  # the first refresh after s
        state, note = _shown(app)
        assert state == starting_state, state
        assert note == words.note_starting, note
        await pilot.pause(2.5)  # the start has failed; the setup read has not
        state, note = _shown(app)
        assert runner.started == 1
        assert note == words.could_not.format(action="start"), note
        assert state == stopped_state, state


_STARTED = json.dumps(
    {
        "status": "success",
        "evidence": {"url": "http://127.0.0.1:40627", "pid": "4821"},
    }
)


class _Start(HandlerOnexCommand):
    """The state reads as stopped at once; a start raises ``raises`` or
    succeeds; once a start has run, reading the setup takes 3 s."""

    def __init__(self, raises: BaseException | None = None) -> None:
        super().__init__()
        self.raises = raises
        self.started = 0

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("dashboard", "start"):
            self.started += 1
            await asyncio.sleep(0.2)
            if self.raises is not None:
                raise self.raises
            return 0, _STARTED, ""
        if argv[:2] == ("dashboard", "status"):
            return 0, (_STARTED if self.started else _STOPPED), ""
        if argv[:1] == ("models",) and self.started:
            await asyncio.sleep(3.0)
        return 0, "{}", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        emit("{}")
        return 0


async def _press_start(pilot: Pilot[int], app: OnexTui) -> None:
    await _type(pilot, "/dashboard")
    await pilot.press("enter")
    for _ in range(6):
        await pilot.pause()
    assert isinstance(app.screen, DashboardScreen)
    await pilot.press("s")


@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
async def test_a_start_that_raises_leaves_the_stopped_state(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """D4."""
    words = tui_design().dashboard
    runner = _Start(OSError(13, "Permission denied", "/var/lib/onex/dashboard"))
    monkeypatch.setattr(cli_tui, "HandlerOnexCommand", lambda: runner)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _press_start(pilot, app)
        for _ in range(10):
            await pilot.pause(0.1)
        state, note = _shown(app)
    assert runner.started == 1
    assert state == words.state_stopped.format(dot_off=words.dot_off), state
    assert note == tui_design().words["problem_dashboard"], note


@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
async def test_a_started_dashboard_no_longer_says_starting(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """D5."""
    words = tui_design().dashboard
    runner = _Start()
    monkeypatch.setattr(cli_tui, "HandlerOnexCommand", lambda: runner)
    app = OnexTui(load_status=_ready)
    async with app.run_test(size=size) as pilot:
        await _press_start(pilot, app)
        for _ in range(20):  # the start answers after 0.2 s
            await pilot.pause(0.05)
            if words.dot_on in _shown(app)[0]:
                break
        await pilot.pause()
        state, note = _shown(app)
    assert words.dot_on in state, state  # running; the setup is still read
    assert note != words.note_starting, note
    assert words.note_started in note, note
