# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Esc ends a running onex task and everything it started (OMN-23413).

Measured 2026-11-13 on the real CLI: SIGKILL of a running `onex delegate`
left its two children alive under PID 1, a multiprocessing resource tracker
and a `spawn_main` worker, so a cancelled task could go on calling the model.

Failure modes:
  C1  cancelling a captured run leaves a process it started running.
  C2  cancelling a streamed run leaves a process it started running.
  C3  (control) a run that finished on its own is not signalled again.

A cancel while onex is still being started: asyncio alone ends only onex itself, and
on Python 3.12 it then waits as long as what onex started lives. Each start is held
here until onex has a child, so the moment does not depend on the load.
  S1  the child lives on, the cancel does not come back, or it comes back while onex
      is not cleaned up yet: each kind of run.
  S2  the same for a cancel in the turns of the loop around the end of the start.
  S3  a second cancel cuts off the clean-up of the first: the child lives on, or, when
      the loop closes right after it, the program does not end.
  S4  the start takes longer than a stopped run is waited for: the cancel waits for
      it without a limit, or the late run lives on.
  S5  a quit that cancels its reads leaves such a run behind.
  S6  a program that left the run's session holds the output: the cancel waits for it.
  S7  onex cannot be started: its error is lost, or the start stays on record.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_command
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)

pytestmark = pytest.mark.unit


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _runner_with_child(tmp_path: Path) -> tuple[HandlerOnexCommand, Path]:
    """An `onex` that starts a long-lived child, records its pid, and waits."""
    pid_file = tmp_path / "child.pid"
    onex = tmp_path / "onex"
    onex.write_text(f"#!/bin/sh\nsleep 300 &\necho $! > {pid_file}\nwait\n")
    onex.chmod(0o755)
    runner = HandlerOnexCommand()
    runner._onex = [str(onex)]  # the fake, in place of the installed onex
    return runner, pid_file


async def _cancel_once_started(
    start: Callable[[], Awaitable[object]], pid_file: Path
) -> int:
    task = asyncio.create_task(start())
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    child = int(pid_file.read_text())
    assert _alive(child)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(40):
        if not _alive(child):
            break
        await asyncio.sleep(0.05)
    return child


async def test_cancelling_a_captured_run_ends_what_it_started(tmp_path: Path) -> None:
    """C1."""
    runner, pid_file = _runner_with_child(tmp_path)
    child = await _cancel_once_started(
        lambda: runner.capture(("delegate", "x")), pid_file
    )
    assert not _alive(child)


async def test_cancelling_a_streamed_run_ends_what_it_started(tmp_path: Path) -> None:
    """C2."""
    runner, pid_file = _runner_with_child(tmp_path)
    child = await _cancel_once_started(
        lambda: runner.stream(("models", "add"), lambda _line: None), pid_file
    )
    assert not _alive(child)


async def test_a_finished_run_answers_normally(tmp_path: Path) -> None:
    """C3."""
    onex = tmp_path / "onex"
    onex.write_text('#!/bin/sh\necho "$@"\n')
    onex.chmod(0o755)
    runner = HandlerOnexCommand()
    runner._onex = [str(onex)]
    code, out, _err = await runner.capture(("delegate", "hi"))
    assert (code, out.strip()) == (0, "delegate hi")


#: Each kind of run. The live one connects a pipe for its steps before it starts onex.
_RUNS: dict[str, tuple[int, Callable[[HandlerOnexCommand], Awaitable[object]]]] = {
    "capture": (0, lambda onex: onex.capture(("delegate", "x"))),
    "stream": (0, lambda onex: onex.stream(("delegate", "x"), lambda _line: None)),
    "capture_live": (
        1,
        lambda onex: onex.capture_live(
            ("delegate", "x"), lambda _line: None, hear=lambda _step: None
        ),
    ),
}


@dataclass
class _Held:
    """A run that is still being started, though onex runs and has a child."""

    task: asyncio.Task[object]
    onex: int
    child: int
    go_on: asyncio.Event  # set: the start goes on to its end

    async def answered(self) -> bool:
        """Whether the cancel came back; what onex started lives for 300 s."""
        await asyncio.wait({self.task}, timeout=8)
        return self.task.done() and self.task.cancelled()

    async def child_ended(self) -> bool:
        for _ in range(60):
            if not _alive(self.child):
                return True
            await asyncio.sleep(0.05)
        return False


async def _hold_a_start(tmp_path: Path, run: str, child: str) -> _Held:
    runner, pid_file = _runner_with_child(tmp_path)
    script = tmp_path / "onex"
    script.write_text(script.read_text().replace("sleep 300", child))
    before, start = _RUNS[run]
    loop: Any = asyncio.get_running_loop()
    connect = loop.connect_read_pipe
    go_on = asyncio.Event()

    async def held(*args: object) -> object:
        nonlocal before
        before -= 1
        if before < 0:
            await go_on.wait()
        return await connect(*args)

    loop.connect_read_pipe = held
    task = asyncio.ensure_future(start(runner))
    try:
        for _ in range(600):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            await asyncio.sleep(0.05)
        pid = int(pid_file.read_text())
        assert not task.done()
        return _Held(task, os.getpgid(pid), pid, go_on)
    except BaseException:
        # A start that has not come to its end would hold the closing of the loop.
        go_on.set()
        task.cancel()
        await asyncio.wait({task}, timeout=8)
        raise


def _soon_ended(child: int) -> bool:
    for _ in range(60):
        if not _alive(child):
            return True
        time.sleep(0.05)
    return False


def _end(child: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(child, signal.SIGKILL)


@contextlib.asynccontextmanager
async def _held_start(
    tmp_path: Path, run: str = "capture", child: str = "sleep 300"
) -> AsyncIterator[_Held]:
    held = await _hold_a_start(tmp_path, run, child)
    try:
        yield held
    finally:
        _end(held.child)
        held.go_on.set()
        held.task.cancel()
        await asyncio.wait({held.task}, timeout=8)


@pytest.mark.parametrize("run", list(_RUNS))
async def test_a_cancel_during_the_start_ends_what_onex_started(
    tmp_path: Path, run: str
) -> None:
    """S1."""
    async with _held_start(tmp_path, run) as held:
        held.task.cancel()
        await asyncio.sleep(0.05)
        held.go_on.set()
        assert await held.answered()
        assert not _alive(held.onex)  # nor a process that nobody has waited for
        assert await held.child_ended()
    assert not handler_onex_command._RUNNING
    assert not handler_onex_command._LAUNCHING


@pytest.mark.parametrize("turns", range(12))
async def test_a_cancel_as_the_start_ends_ends_what_onex_started(
    tmp_path: Path, turns: int
) -> None:
    """S2."""
    async with _held_start(tmp_path) as held:
        held.go_on.set()
        for _ in range(turns):
            await asyncio.sleep(0)
        held.task.cancel()
        assert (await held.answered(), await held.child_ended()) == (True, True)


async def test_a_second_cancel_during_the_start_leaves_nothing_running(
    tmp_path: Path,
) -> None:
    """S3."""
    async with _held_start(tmp_path) as held:
        held.task.cancel()
        await asyncio.sleep(0.05)
        held.task.cancel()
        await asyncio.sleep(0.05)
        held.go_on.set()
        assert (await held.answered(), await held.child_ended()) == (True, True)


async def _cancel_twice_and_close(tmp_path: Path) -> None:
    held = await _hold_a_start(tmp_path, "capture", "sleep 300")
    held.task.cancel()
    await asyncio.sleep(0)
    held.task.cancel()
    asyncio.get_running_loop().call_later(0.2, held.go_on.set)
    await asyncio.wait({held.task}, timeout=8)


def test_a_second_cancel_and_then_the_end_of_the_program(tmp_path: Path) -> None:
    """S3, in a program of its own: only there the loop closes right after the cancel."""
    try:
        ended = subprocess.run(
            [sys.executable, __file__, str(tmp_path)], timeout=60, check=False
        ).returncode
    except subprocess.TimeoutExpired:
        ended = None
    pid_file = tmp_path / "child.pid"
    assert pid_file.exists(), (
        f"onex has started nothing, the program ended with {ended}"
    )
    child = int(pid_file.read_text())
    try:
        assert (ended, _soon_ended(child)) == (0, True)
    finally:
        _end(child)


async def test_a_start_that_ends_late_leaves_nothing_running(tmp_path: Path) -> None:
    """S4."""
    async with _held_start(tmp_path) as held:
        held.task.cancel()
        assert await held.answered()
        held.go_on.set()
        assert await held.child_ended()


async def test_a_quit_during_the_start_leaves_nothing_running(tmp_path: Path) -> None:
    """S5."""
    async with _held_start(tmp_path) as held:
        quit_ = asyncio.create_task(
            handler_onex_command.stop_and_reap_running([held.task])
        )
        await asyncio.sleep(0.05)
        held.go_on.set()
        await quit_
        assert (held.task.done(), await held.child_ended()) == (True, True)


async def test_a_program_outside_the_session_does_not_hold_the_cancel(
    tmp_path: Path,
) -> None:
    """S6."""
    code = "import os, time; os.setsid(); time.sleep(300)"
    async with _held_start(tmp_path, child=f"{sys.executable} -c '{code}'") as held:
        for _ in range(600):
            if os.getsid(held.child) == held.child:
                break
            await asyncio.sleep(0.05)
        assert os.getsid(held.child) == held.child
        held.task.cancel()
        await asyncio.sleep(0.05)
        held.go_on.set()
        assert await held.answered()


async def test_an_onex_that_cannot_start_says_so(tmp_path: Path) -> None:
    """S7."""
    runner = HandlerOnexCommand()
    runner._onex = [str(tmp_path / "no-onex")]
    with pytest.raises(FileNotFoundError):
        await runner.capture(("delegate", "x"))
    assert not handler_onex_command._LAUNCHING


if __name__ == "__main__":
    asyncio.run(_cancel_twice_and_close(Path(sys.argv[1])))
