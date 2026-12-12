# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the installed `onex` for the TUI, as a user would (OMN-23413).

The TUI is a front end only: every palette command and every delegation runs
the same `onex` command the CLI runs, through this handler. A cancelled run
stops its process. Bound in this node's contract under cli_served_handlers.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
from collections.abc import Callable, Iterable
from typing import Any

from omnimarket.handlers.onex_launcher import onex_argv

#: The onex runs in flight. A hangup or terminate ends them with the TUI
#: (OMN-26620 AC121): each run is its own session, so nothing else would.
_RUNNING: set[asyncio.subprocess.Process] = set()
#: The tasks whose onex run is still being started (OMN-26620 AC39): its child
#: can exist before create_subprocess_exec hands the run back.
_LAUNCHING: set[asyncio.Task[Any]] = set()


def stop_running() -> None:
    """End every onex run in flight and the processes each started, as Esc does."""
    for process in list(_RUNNING):
        _stop(process)


def _stop(process: asyncio.subprocess.Process) -> None:
    """End a cancelled onex run and every process it started, so none keeps working.

    OMN-23413: killing only the onex process left `onex delegate`'s
    multiprocessing worker and resource tracker running under PID 1, so a
    cancelled task could go on calling the model. Each run is started in its
    own session (start_new_session=True), so its pid is its process group and
    the whole group is ended. Drafted by onex delegate run b201a7e0.
    """
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(ProcessLookupError):
            process.kill()


#: How long a stopped run is waited for (OMN-26620 AC39): a quit never hangs on one.
_REAP_SECONDS = 2.0


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Stop a cancelled run and wait until it is reaped and its pipes are closed.

    OMN-26620 AC39: a run killed but not waited for was still a child, and its
    transport was collected after the loop closed (``Event loop is closed``).
    A process that left the run's session can hold a pipe open; after
    ``_REAP_SECONDS`` the transport is closed without it.
    """
    _stop(process)

    async def _drained() -> None:
        # A full pipe pauses reading, and a paused pipe never sees its end.
        streams = (process.stdout, process.stderr)
        await asyncio.gather(*(s.read() for s in streams if s is not None))
        await process.wait()

    try:
        await asyncio.wait_for(_drained(), _REAP_SECONDS)
    except TimeoutError:
        transport = getattr(process, "_transport", None)
        if transport is not None:
            transport.close()


async def stop_and_reap_running(owned: Iterable[asyncio.Task[Any]] = ()) -> None:
    """Cancel the caller's own tasks, end every onex run in flight or still
    starting, and wait until each is reaped and each task has ended (OMN-26620
    AC39), at most a little longer than one run's bounded reap. Runs end in
    their own tasks, whichever task holds them, so a reader whose handle was
    dropped is waited for too; a run handed back meanwhile is ended as well."""
    tasks = list(owned)
    for task in tasks:
        task.cancel()
    stopped: set[asyncio.subprocess.Process] = set()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _REAP_SECONDS + 1.0
    while loop.time() < deadline:
        for process in _RUNNING - stopped:
            _stop(process)
            stopped.add(process)
        if not (_RUNNING or _LAUNCHING or any(not task.done() for task in tasks)):
            return
        await asyncio.sleep(0.02)


#: The locked core resolves a group it classes INTERNAL (config, delegation, models)
#: only with this switch on; the TUI runs its own customer list, so its onex runs set it.
_CORE_SURFACE_SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"


def _env() -> dict[str, str]:
    return {**os.environ, _CORE_SURFACE_SWITCH: "1"}


class HandlerOnexCommand:
    """Runs the installed `onex` beside this interpreter, as a user would."""

    def __init__(self) -> None:
        self._onex = onex_argv()

    async def _launch(
        self, argv: tuple[str, ...], stdin: str | None, stderr: int
    ) -> asyncio.subprocess.Process:
        """Start one onex run in its own session; it is in ``_RUNNING`` from the
        moment it is handed back, and its task is in ``_LAUNCHING`` until then."""
        task = asyncio.current_task()
        if task is not None:
            _LAUNCHING.add(task)
        try:
            process = await asyncio.create_subprocess_exec(
                *self._onex,
                *argv,
                stdin=asyncio.subprocess.DEVNULL
                if stdin is None
                else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
                start_new_session=True,
                env=_env(),
            )
        finally:
            if task is not None:
                _LAUNCHING.discard(task)
        _RUNNING.add(process)
        return process

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        process = await self._launch(argv, stdin, asyncio.subprocess.STDOUT)
        assert process.stdout is not None
        try:
            try:
                if stdin is not None and process.stdin is not None:
                    process.stdin.write(stdin.encode())
                    await process.stdin.drain()
                    process.stdin.close()
                async for raw in process.stdout:
                    emit(raw.decode(errors="replace").rstrip("\n"))
                # A run can close its output and go on: the wait is cancellable too.
                return await process.wait()
            except asyncio.CancelledError:
                await _reap(process)
                raise
        finally:
            _RUNNING.discard(process)

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        process = await self._launch(argv, stdin, asyncio.subprocess.PIPE)
        try:
            out, err = await process.communicate(
                None if stdin is None else stdin.encode()
            )
        except asyncio.CancelledError:
            await _reap(process)
            raise
        finally:
            _RUNNING.discard(process)
        return (
            await process.wait(),
            out.decode(errors="replace"),
            err.decode(errors="replace"),
        )

    async def capture_live(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> tuple[int, str, str]:
        """Like ``capture``, but each stderr line is heard as the command writes it."""
        process = await self._launch(argv, stdin, asyncio.subprocess.PIPE)
        assert process.stdout is not None
        assert process.stderr is not None
        err_lines: list[str] = []

        async def _read_err() -> None:
            assert process.stderr is not None
            async for raw in process.stderr:
                line = raw.decode(errors="replace").rstrip("\n")
                err_lines.append(line)
                emit(line)

        try:
            try:
                if stdin is not None and process.stdin is not None:
                    process.stdin.write(stdin.encode())
                    await process.stdin.drain()
                    process.stdin.close()
                out_raw, _ = await asyncio.gather(process.stdout.read(), _read_err())
                code = await process.wait()
            except asyncio.CancelledError:
                await _reap(process)
                raise
        finally:
            _RUNNING.discard(process)
        return (code, out_raw.decode(errors="replace"), "\n".join(err_lines))

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return subprocess.run([*self._onex, *argv], check=False, env=_env()).returncode
