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
import sys
from collections.abc import Callable
from pathlib import Path

#: The onex runs in flight. A hangup or terminate ends them with the TUI
#: (OMN-26620 AC121): each run is its own session, so nothing else would.
_RUNNING: set[asyncio.subprocess.Process] = set()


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


#: The locked core resolves a group it classes INTERNAL (config, delegation, models)
#: only with this switch on; the TUI runs its own customer list, so its onex runs set it.
_CORE_SURFACE_SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"


def _env() -> dict[str, str]:
    return {**os.environ, _CORE_SURFACE_SWITCH: "1"}


class HandlerOnexCommand:
    """Runs the installed `onex` beside this interpreter, as a user would."""

    def __init__(self) -> None:
        self._onex = str(Path(sys.executable).parent / "onex")

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        process = await asyncio.create_subprocess_exec(
            self._onex,
            *argv,
            stdin=asyncio.subprocess.DEVNULL
            if stdin is None
            else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            env=_env(),
        )
        assert process.stdout is not None
        _RUNNING.add(process)
        try:
            if stdin is not None and process.stdin is not None:
                process.stdin.write(stdin.encode())
                await process.stdin.drain()
                process.stdin.close()
            try:
                async for raw in process.stdout:
                    emit(raw.decode(errors="replace").rstrip("\n"))
            except asyncio.CancelledError:
                _stop(process)
                raise
            return await process.wait()
        finally:
            _RUNNING.discard(process)

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            self._onex,
            *argv,
            stdin=asyncio.subprocess.DEVNULL
            if stdin is None
            else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            env=_env(),
        )
        _RUNNING.add(process)
        try:
            out, err = await process.communicate(
                None if stdin is None else stdin.encode()
            )
        except asyncio.CancelledError:
            _stop(process)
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
        process = await asyncio.create_subprocess_exec(
            self._onex,
            *argv,
            stdin=asyncio.subprocess.DEVNULL
            if stdin is None
            else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            env=_env(),
        )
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
            if stdin is not None and process.stdin is not None:
                process.stdin.write(stdin.encode())
                await process.stdin.drain()
                process.stdin.close()
            out_raw, _ = await asyncio.gather(process.stdout.read(), _read_err())
        except asyncio.CancelledError:
            _stop(process)
            raise
        return (
            await process.wait(),
            out_raw.decode(errors="replace"),
            "\n".join(err_lines),
        )

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return subprocess.run([self._onex, *argv], check=False, env=_env()).returncode
