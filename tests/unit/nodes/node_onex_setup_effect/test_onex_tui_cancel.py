# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A slow delegation shows progress and can be cancelled (OMN-23413).

Failure modes:
  F1. A slow model looks like a hang: nothing says the task is still running.
  F2. Esc or Ctrl+C cannot stop a running task, because the app awaits it on
      the input handler and stops reading keys.
  F3. Ctrl+C with nothing running does not quit, or with a task running quits
      instead of cancelling it.
  F4. A second task starts on top of a running one.
  F5. Esc on a cloud task says "cancelled", although the cloud goes on with it and it can
      cost money (OMN-27629 Amendment 26, point 3); or a local task gets those words.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _commands, _root
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _ready,
)

pytestmark = pytest.mark.unit


class _SlowRunner:
    """A delegation that never answers until it is cancelled."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.cancelled = 0

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        self.calls.append(argv)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return 0, "", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        return 0

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return 0


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model="slow-27b", delegation="off")


def _status_text(app: OnexTui) -> str:
    return str(app.query_one("#status").render())


def _log(app: OnexTui) -> str:
    return "\n".join(str(line) for line in app.query_one("#output").lines)


async def _ask[T](pilot: Pilot[T], text: str) -> None:
    for key in text:
        await pilot.press("space" if key == " " else key)
    await pilot.press("enter")


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
async def test_a_running_task_shows_progress_and_the_key_cancels_it(key: str) -> None:
    """F1, F2, F3."""
    runner = _SlowRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        await _ask(pilot, "hi")
        await pilot.pause(1.2)
        assert _commands(runner) == [("delegate", "hi", "--json")]
        # The live line says it (OMN-23413); the status bar no longer repeats it.
        # Amended 2026-12-06 (key audit 2, review): esc cancel, as everywhere.
        assert "esc cancel" in str(app.query_one("#activity").render())
        await pilot.press(key)
        await pilot.pause()
        assert runner.cancelled == 1
        assert "cancelled after" in _log(app)
        # Amended 2026-12-06 (review R2-5): today's words, so this can fail.
        assert "esc cancel" not in _status_text(app)
        assert app.is_running


@pytest.mark.parametrize("size", [(80, 24), (140, 40)], ids=["80x24", "140x40"])
@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
@pytest.mark.parametrize("cloud", [True, False], ids=["cloud", "local"])
async def test_cloud_runs_once_esc_says_that_a_cloud_task_goes_on(
    cloud: bool,
    key: str,
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F5."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    _ready(tmp_path)
    runner = _SlowRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=size) as pilot:
        if cloud:
            await pilot.press("shift+tab")
            await pilot.pause()
        await _ask(pilot, "hi")
        await pilot.pause()
        sent = [call for call in runner.calls if "delegate" in call]
        assert [call[0] for call in sent] == ["cloud" if cloud else "delegate"]
        await pilot.press(key)
        await pilot.pause()
        said = " ".join(_log(app).split())
        assert runner.cancelled == 1
        assert app.is_running
    left = (
        r"onex stopped waiting after \d+s\. The task may still run on DEV and cost money: "
        r"look for it on your dashboard before you send it again\."
    )
    assert bool(re.search(left, said)) is cloud, said
    assert ("cancelled after" in said) is not cloud, said


class _SlowPage(_SlowRunner):
    """A command with a page, /doctor for one, that never ends by itself."""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        return (await self.capture(argv, stdin))[0]


async def test_cloud_runs_once_esc_on_other_work_says_cancelled_with_cloud_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F5: /doctor is no cloud task, whatever Cloud is."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    _ready(tmp_path)
    runner = _SlowPage()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app._cloud
        await pilot.press(*"/doctor", "enter")
        await pilot.pause()
        assert any("doctor" in call for call in runner.calls), runner.calls
        await pilot.press("escape")
        await pilot.pause()
        said = " ".join(_log(app).split())
    assert "cancelled after" in said, said
    assert "onex stopped waiting" not in said, said


async def test_a_second_task_waits_for_the_first() -> None:
    """F4."""
    runner = _SlowRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        await _ask(pilot, "one")
        await pilot.pause()
        await _ask(pilot, "two")
        await pilot.pause()
        assert _commands(runner) == [("delegate", "one", "--json")]
        assert "a task is still running" in _log(app)
        await pilot.press("escape")
        await pilot.pause()


async def test_ctrl_c_with_nothing_running_quits() -> None:
    """F3."""
    app = OnexTui(root=_root, runner=_SlowRunner(), load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("ctrl+c")
        await pilot.pause()
    assert app.return_code == 0


async def test_slash_quit_leaves_the_tui() -> None:
    app = OnexTui(root=_root, runner=_SlowRunner(), load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        for key in "/quit":
            await pilot.press("slash" if key == "/" else key)
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_code == 0
