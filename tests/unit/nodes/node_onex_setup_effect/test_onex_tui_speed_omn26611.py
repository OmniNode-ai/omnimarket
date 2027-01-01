# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex TUI answers a command without a new program and shows its step (OMN-26611).

Failure modes, each with a test that fails without the change:
  F1. A short read command starts a new onex program (2.3 to 3.2 s of start-up
      before any work) although the TUI already holds the command tree.
  F2. A command run here leaks its output into the TUI's own terminal, loses its
      exit code, or leaves sys.stdout replaced after it ends.
  F3. Two commands run here at once and mix their output.
  F4. A command that waits (a model, the network) is run here, where Esc could
      not end it; it must keep the subprocess path.
  F5. A palette command that waits shows no busy sign and Esc cannot stop it.
  F6. A command typed while a task runs cancels that task.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import click
import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_command
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _commands, _root

pytestmark = pytest.mark.unit


@click.group()
def _tree() -> None:
    """A stand-in for the onex command tree."""


@_tree.group("models")
def _models() -> None:
    """models"""


@_models.command("list")
def _models_list() -> None:
    click.echo("listed")
    click.echo("warned", err=True)


@_tree.command("serve")
def _serve() -> None:
    click.echo("served")


@_tree.command("leave")
def _leave() -> None:
    raise SystemExit(3)


@_tree.command("tell")
@click.argument("word")
def _tell(word: str) -> None:
    import time

    for _ in range(3):
        click.echo(word)
        time.sleep(0.02)


def _runs_here_for(monkeypatch: pytest.MonkeyPatch, *paths: tuple[str, ...]) -> None:
    """Name the paths this test's stand-in command tree runs in-process."""
    monkeypatch.setattr(
        handler_onex_command,
        "tui_design",
        lambda: SimpleNamespace(in_process=paths),
    )


class _Spawns:
    """Counts the programs the handler starts, and refuses to start one."""

    def __init__(self) -> None:
        self.argv: list[tuple[Any, ...]] = []

    def __call__(self, args: Any, *_rest: Any, **_kw: Any) -> None:
        self.argv.append(tuple(args))
        raise OSError("no program is started in this test")


@pytest.fixture
def spawns(monkeypatch: pytest.MonkeyPatch) -> _Spawns:
    spy = _Spawns()
    # asyncio starts its programs with it too.
    monkeypatch.setattr(subprocess.Popen, "__init__", spy)
    return spy


def test_the_design_lists_short_reads_and_no_command_that_waits() -> None:
    """F4: the list holds reads, never delegate, serve, login or the like."""
    paths = tui_design().in_process
    assert ("models", "list") in paths
    for waiting in (
        "delegate",
        "serve",
        "login",
        "logout",
        "update",
        "dashboard start",
    ):
        assert not any(" ".join(path).startswith(waiting) for path in paths), waiting


async def test_a_short_read_runs_here_without_starting_a_program(
    spawns: _Spawns,
) -> None:
    """F1, F2: output and exit come back, nothing is spawned, stdout is restored."""
    before = (sys.stdout, sys.stderr)
    code, out, err = await HandlerOnexCommand(root=_tree).capture(("models", "list"))
    assert (code, out.strip(), err.strip()) == (0, "listed", "warned")
    assert spawns.argv == []
    assert (sys.stdout, sys.stderr) == before


async def test_a_command_that_is_not_on_the_list_still_starts_a_program(
    spawns: _Spawns,
) -> None:
    """F4, and the control for the test above: the spy does see a spawn."""
    with pytest.raises(OSError, match="no program is started"):
        await HandlerOnexCommand(root=_tree).capture(("serve",))
    assert len(spawns.argv) == 1


async def test_a_command_with_stdin_is_not_run_here(spawns: _Spawns) -> None:
    """F4: text fed on stdin needs a process."""
    with pytest.raises(OSError, match="no program is started"):
        await HandlerOnexCommand(root=_tree).capture(("models", "list"), stdin="x")
    assert len(spawns.argv) == 1


async def test_an_exit_code_and_a_stream_come_back_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2: SystemExit(3) is the return value; stream() emits one merged line each."""
    _runs_here_for(monkeypatch, ("leave",), ("models",))
    handler = HandlerOnexCommand(root=_tree)
    assert (await handler.capture(("leave",)))[0] == 3
    heard: list[str] = []
    assert await handler.stream(("models", "list"), heard.append) == 0
    assert heard == ["listed", "warned"]


async def test_two_commands_at_once_keep_their_own_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3."""
    _runs_here_for(monkeypatch, ("tell",))
    handler = HandlerOnexCommand(root=_tree)
    one, two = await asyncio.gather(
        handler.capture(("tell", "aaa")), handler.capture(("tell", "bbb"))
    )
    assert one[1].split() == ["aaa"] * 3
    assert two[1].split() == ["bbb"] * 3


class _SlowRunner:
    """A command that never answers until it is cancelled; with ``only``, just
    the commands that start with that word wait and the others answer at once."""

    def __init__(self, only: str | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.cancelled = 0
        self._only = only

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        self.calls.append(argv)
        if self._only and argv[0] != self._only:
            return 0, "", ""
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
        self.calls.append(argv)
        if self._only and argv[0] != self._only:
            return 0
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return 0

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return 0


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model="slow-27b", delegation="off")


def _log(app: OnexTui) -> str:
    return "\n".join(str(line) for line in app.query_one("#output").lines)


async def _type[T](pilot: Pilot[T], text: str) -> None:
    for key in text:
        await pilot.press("space" if key == " " else key)
    await pilot.press("enter")


async def test_a_waiting_palette_command_shows_its_step_and_esc_ends_it() -> None:
    """F5."""
    runner = _SlowRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/doctor")
        await pilot.pause(0.6)
        live = str(app.query_one("#activity").render())
        assert "Running doctor" in live
        assert "esc cancel" in live
        await pilot.press("escape")
        await pilot.pause()
        assert runner.cancelled == 1
        assert "cancelled after" in _log(app)
        assert app.query_one("#activity").display is False


async def test_a_command_typed_during_a_task_does_not_cancel_the_task() -> None:
    """F6."""
    runner = _SlowRunner(only="delegate")
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "hi")
        await pilot.pause(0.3)
        assert app._active_task is not None
        await _type(pilot, "/doctor")
        await pilot.pause(0.3)
        assert runner.cancelled == 0
        assert app._active_task is not None
        assert _commands(runner)[0] == ("delegate", "hi", "--json")
        await pilot.press("escape")
        await pilot.pause()
