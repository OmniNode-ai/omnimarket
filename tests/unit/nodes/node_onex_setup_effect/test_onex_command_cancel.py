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
      Also in the first turns, when onex runs and nothing else has been done for it.
  S3  a second cancel cuts off the clean-up of the first: the child lives on, or, when
      the loop closes right after it, the program does not end.
  S4  the start never comes to its end: the cancel waits for it, or the child lives on.
  S5  a quit that cancels its reads leaves such a run behind.
  S6  a program that left the run's session holds the output: the cancel waits for it.
  S7  onex cannot be started: its error is lost, or the run or a pipe stays behind.
  S8  the program ends while the start goes on (a quit, two quits, Esc and a quit, no
      waiting at all, the onex TUI itself): it stands still, or the child lives on.

  S9  what hears the run breaks off with an error of its own: the run goes on.
  S10 a quit comes back before the slower of two runs is reaped and off the record.

What a run is given and what it answers, in every kind of run:
  N1  a large input and a large answer wait for each other for ever.
  N2  onex ends without reading its input: an error comes in place of its answer.
  N3  a run that has ended leaves a pipe open, or stays on record.
  N4  a run that has told its steps and ended is waited for all the same.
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

import psutil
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
    (tmp_path / "children").touch()
    onex.write_text(
        "#!/bin/sh\nsleep 300 &\n"
        f"echo $! >> {tmp_path}/children\necho $! > {pid_file}\nwait\n"
    )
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


def _onex_running(tmp_path: Path) -> list[int]:
    found = []
    for process in psutil.process_iter(["pid", "cmdline"]):
        if f"{tmp_path}/onex" in (process.info["cmdline"] or []):
            found.append(process.info["pid"])
    return found


@pytest.mark.parametrize("run", list(_RUNS))
async def test_a_cancel_in_the_first_turns_ends_onex(tmp_path: Path, run: str) -> None:
    """S2."""
    runner, _ = _runner_with_child(tmp_path)
    for turns in range(16):
        task = asyncio.ensure_future(_RUNS[run][1](runner))
        for _ in range(turns):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        children = [int(pid) for pid in (tmp_path / "children").read_text().split()]
        left = _onex_running(tmp_path)
        left += [child for child in children if not _soon_ended(child)]
        for pid in left:
            _end(pid)
        assert (turns, left) == (turns, [])


async def test_a_second_cancel_during_the_start_leaves_nothing_running(
    tmp_path: Path,
) -> None:
    """S3."""
    async with _held_start(tmp_path) as held:
        held.task.cancel()
        await asyncio.sleep(0)  # the run is being ended, its task has not come back
        assert not held.task.done()
        held.task.cancel()
        assert (await held.answered(), await held.child_ended()) == (True, True)


async def test_a_quit_waits_for_the_slower_of_two_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10."""
    runner, _ = _runner_with_child(tmp_path)
    reap, asked = handler_onex_command._reap, list[subprocess.Popen[bytes]]()

    async def first_slowly(process: subprocess.Popen[bytes]) -> None:
        asked.append(process)
        await reap(process)
        if process is asked[0]:
            await asyncio.sleep(0.5)

    monkeypatch.setattr(handler_onex_command, "_reap", first_slowly)
    reads = asyncio.gather(*(runner.capture(("delegate", "x")) for _ in range(2)))
    children, running = tmp_path / "children", handler_onex_command._RUNNING
    async with asyncio.timeout(20):
        while len(running) < 2 or len(children.read_text().split()) < 2:
            await asyncio.sleep(0.01)
    try:
        await handler_onex_command.stop_and_reap_running([reads])
        left = len(handler_onex_command._LAUNCHING), len(running)
        pids = [int(pid) for pid in children.read_text().split()]
        alive = [pid for pid in pids if not _soon_ended(pid)]
        assert (left, len(asked), alive) == ((0, 0), 2, [])
    finally:
        for pid in children.read_text().split():
            _end(int(pid))
        reads.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reads


async def _end_while_starting(tmp_path: Path, way: str) -> None:
    """The start never ends by itself. Returning from here closes the loop."""
    held = await _hold_a_start(tmp_path, "capture", "sleep 300")
    stop = handler_onex_command.stop_and_reap_running
    if way == "quit":
        await stop([held.task])
    elif way == "two quits":
        await asyncio.gather(stop([held.task]), stop([held.task]))
    elif way == "esc and quit":
        held.task.cancel()
        await asyncio.sleep(0)
        await stop([held.task])
    elif way == "esc twice":
        held.task.cancel()
        await asyncio.sleep(0)
        held.task.cancel()
    elif way == "esc":
        held.task.cancel()
        await asyncio.sleep(0)


def _quit_the_tui_while_starting(tmp_path: Path) -> None:
    """The onex TUI, quit while none of its own first runs has come through its start."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    onex = str(tmp_path / "onex")
    handler_onex_command.onex_argv = lambda: [onex]
    runner, pid_file = _runner_with_child(tmp_path)
    assert runner._onex == [onex]
    loops: Any = asyncio.base_events.BaseEventLoop

    async def never(*_: object) -> None:
        await asyncio.Event().wait()

    loops.connect_read_pipe = never

    async def quit_(pilot: Any) -> None:
        while not (pid_file.exists() and pid_file.read_text().strip()):
            await asyncio.sleep(0.05)
        signal.alarm(60)  # from here on, standing still is the fault
        await pilot.press("ctrl+c")

    cli_tui.OnexTui().run(headless=True, size=(100, 30), auto_pilot=quit_)


@pytest.mark.timeout(240)  # the TUI took 46 s to start onex on two crowded cores
@pytest.mark.parametrize(
    "way", ["quit", "two quits", "esc and quit", "esc twice", "esc", "nothing", "tui"]
)
def test_the_end_of_the_program_during_a_start(tmp_path: Path, way: str) -> None:
    """S3 and S8, in a program of its own: only there the loop closes."""
    home = {name: str(tmp_path) for name in ("HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")}
    try:
        ended = subprocess.run(
            [sys.executable, __file__, str(tmp_path), way],
            env={**os.environ, **home},
            timeout=180,
            check=False,
        ).returncode
    except subprocess.TimeoutExpired:
        ended = None
    children = [int(pid) for pid in (tmp_path / "children").read_text().split()]
    try:
        assert children, f"onex has started nothing, the program ended with {ended}"
        left = [child for child in children if not _soon_ended(child)]
        assert (ended, left) == (0, [])
    finally:
        for child in children:
            _end(child)


async def test_a_start_that_never_ends_leaves_nothing_running(tmp_path: Path) -> None:
    """S4."""
    async with _held_start(tmp_path) as held:
        held.task.cancel()
        assert (await held.answered(), await held.child_ended()) == (True, True)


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


def _open_files() -> set[str]:
    """What this program holds open: its pipes and files by their own names."""
    found = set()
    for name in os.listdir("/dev/fd"):
        with contextlib.suppress(OSError):
            found.add(f"{name} {os.fstat(int(name)).st_ino}")
    return found


@pytest.mark.parametrize("run", list(_RUNS))
async def test_an_onex_that_cannot_start_says_so(tmp_path: Path, run: str) -> None:
    """S7."""
    runner = HandlerOnexCommand()
    runner._onex = [str(tmp_path / "no-onex")]
    before = _open_files()
    with pytest.raises(FileNotFoundError):
        await _RUNS[run][1](runner)
    await asyncio.sleep(0.05)
    assert _open_files() <= before
    assert not handler_onex_command._LAUNCHING


@pytest.mark.parametrize("run", ["stream", "capture_live"])
async def test_an_error_in_what_hears_a_run_ends_the_run(
    tmp_path: Path, run: str
) -> None:
    """S9."""
    runner, pid_file = _runner_with_child(tmp_path)
    script = tmp_path / "onex"
    script.write_text(script.read_text().replace("wait\n", "echo said >&2\nwait\n"))

    def breaks(_line: str) -> None:
        raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError) as error:
        await getattr(runner, run)(("delegate", "x"), breaks)
    child = int(pid_file.read_text())
    try:
        assert _soon_ended(child), error  # the error still holds on to the run
        assert not handler_onex_command._RUNNING
    finally:
        _end(child)


_GIVEN = "a line of the task\n" * 120_000  # over 2 MB, a pipe holds 64 KiB


async def _answer(tmp_path: Path, run: str, script: str) -> tuple[int, str, str]:
    """What a run answers to ``_GIVEN``, and that nothing of it stays behind."""
    onex = tmp_path / "onex"
    onex.write_text(f"#!/bin/sh\n{script}\n")
    onex.chmod(0o755)
    runner = HandlerOnexCommand()
    runner._onex = [str(onex)]
    before, heard = _open_files(), list[str]()
    argv = ("delegate", "x")
    async with asyncio.timeout(20):
        if run == "capture":
            answer = await runner.capture(argv, _GIVEN)
        elif run == "stream":
            code = await runner.stream(argv, heard.append, _GIVEN)
            answer = code, "".join(f"{line}\n" for line in heard), ""
        else:
            answer = await runner.capture_live(
                argv, heard.append, _GIVEN, hear=lambda _step: None
            )
    await asyncio.sleep(0.05)
    assert _open_files() <= before
    assert not handler_onex_command._RUNNING
    return answer


@pytest.mark.parametrize("run", list(_RUNS))
async def test_a_large_input_and_a_large_answer(tmp_path: Path, run: str) -> None:
    """N1 and N3."""
    assert await _answer(tmp_path, run, "cat") == (0, _GIVEN, "")


@pytest.mark.parametrize("run", list(_RUNS))
async def test_an_onex_that_does_not_read_its_input(tmp_path: Path, run: str) -> None:
    """N2 and N3."""
    assert await _answer(tmp_path, run, "echo no; exit 3") == (3, "no\n", "")


async def test_a_run_that_told_its_steps_is_not_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N4: only a program left behind is given this time, never a run that ended."""
    monkeypatch.setattr(handler_onex_command, "_DRAIN_SECONDS", 60.0)
    assert await _answer(tmp_path, "capture_live", "cat >/dev/null; echo done") == (
        0,
        "done\n",
        "",
    )


if __name__ == "__main__":
    folder, how = Path(sys.argv[1]), sys.argv[2]
    if how == "tui":
        _quit_the_tui_while_starting(folder)
    else:
        asyncio.run(_end_while_starting(folder, how))
