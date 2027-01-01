# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the installed `onex` for the TUI, as a user would (OMN-23413).

The TUI is a front end only: every palette command and every delegation runs
the same `onex` command the CLI runs, through this handler. A cancelled run
stops its process. Bound in this node's contract under cli_served_handlers.

OMN-26611: starting a new `onex` program cost 2.3 to 3.2 s before any work, so a
short read or setup command (the paths listed under ``in_process`` in
tui_design.yaml) runs inside the running TUI instead: the same click command
tree is invoked in a worker thread with its output captured and ``SystemExit``
caught. A command that waits on a model or a network, serves, prompts, or is
fed text on stdin keeps the subprocess path, so cancelling it still ends its
whole process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import signal
import subprocess
import sys
import threading
import traceback
from collections.abc import AsyncIterator, Callable, Iterable
from contextvars import ContextVar
from typing import Any, TextIO, cast

import click

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.delegate_in_this_process import in_this_process
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.handlers.run_progress import LISTENER, RunProgress, from_line
from omnimarket.handlers.task_context import ON_STDIN, TaskContext
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_DRAIN_SECONDS = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "progress_drain_seconds",
    )
)

# OMN-26611 (2026-12-13, option A): the reads the TUI starts while it starts
# up stay separate onex runs, so a quit during start-up ends them (OMN-26620);
# a read the user starts afterwards runs inside the TUI. A thread cannot be
# stopped, so a start-up read held open would otherwise hold the quit.
SEPARATE_RUNS: ContextVar[bool] = ContextVar("onex_separate_runs", default=False)

#: The onex runs in flight. A hangup or terminate ends them with the TUI
#: (OMN-26620 AC121): each run is its own session, so nothing else would.
#: By the start each came from.
_RUNNING: dict[
    asyncio.Task[asyncio.subprocess.Process], asyncio.subprocess.Process
] = {}
#: The starts whose onex run is not handed back yet (OMN-26620 AC39): its child
#: can exist before create_subprocess_exec hands the run back.
_LAUNCHING: set[asyncio.Task[asyncio.subprocess.Process]] = set()


def stop_running() -> None:
    """End every onex run in flight and the processes each started, as Esc does."""
    for process in list(_RUNNING.values()):
        _stop(process)


#: The capture a worker thread's output goes to, by stream name; a thread with
#: none writes to the real stream.
_ROUTE = threading.local()
_ROUTE_LOCK = threading.Lock()


class _RouteState:
    """How many in-process commands run, the streams to put back after, and those that
    stand in for them meanwhile."""

    users = 0
    before: tuple[TextIO, TextIO] | None = None
    during: tuple[TextIO, TextIO] | None = None


class _Routed:
    """Stands in for sys.stdout or sys.stderr while in-process commands run: a
    worker thread running one writes to its own capture, any other thread to the
    stream that was there."""

    def __init__(self, name: str, real: TextIO) -> None:
        self._name = name
        self._real = real

    def _target(self) -> TextIO:
        captured: TextIO | None = getattr(_ROUTE, self._name, None)
        return captured or self._real

    def write(self, text: str) -> int:
        return self._target().write(text)

    def flush(self) -> None:
        self._target().flush()

    def isatty(self) -> bool:
        return self._target().isatty()

    def __getattr__(self, name: str) -> object:
        return getattr(self._target(), name)


def route_commands() -> None:
    """From now on, what an in-process command says goes to its capture alone. The TUI
    calls this before it takes the terminal: a read that outlasts it would otherwise
    write into the terminal that it gave back (OMN-26620 AC221)."""
    sys.stdout = cast(TextIO, _Routed("out", sys.stdout))
    sys.stderr = cast(TextIO, _Routed("err", sys.stderr))


def _route_in() -> None:
    with _ROUTE_LOCK:
        if _RouteState.users == 0:
            _RouteState.before = sys.stdout, sys.stderr
            route_commands()
            _RouteState.during = sys.stdout, sys.stderr
        _RouteState.users += 1


def _route_out() -> None:
    with _ROUTE_LOCK:
        _RouteState.users -= 1
        # Not once the TUI is gone: these streams went with it.
        in_place = (sys.stdout, sys.stderr) == _RouteState.during
        if _RouteState.users == 0 and _RouteState.before and in_place:
            sys.stdout, sys.stderr = _RouteState.before


def _exit_code(code: object) -> int:
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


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


def _stop_started(start: asyncio.Task[asyncio.subprocess.Process]) -> None:
    """End the run that a start handed back, if it did."""
    if not start.cancelled() and start.exception() is None:
        _stop(start.result())


async def _reap(start: asyncio.Task[asyncio.subprocess.Process]) -> None:
    """Stop a cancelled run and wait until it is reaped and its pipes are closed.

    A run that is still being started is started first, which takes no time of its
    own. Left to asyncio, a cancel would end only the onex process, and on Python 3.12
    wait as long as anything onex started holds a pipe.

    OMN-26620 AC39: a run killed but not waited for was still a child, and its
    transport was collected after the loop closed (``Event loop is closed``).
    A process that left the run's session can hold a pipe open; after
    ``_REAP_SECONDS`` the transport is closed without it.
    """
    loop = asyncio.get_running_loop()
    until = loop.time() + _REAP_SECONDS
    while not start.done() and loop.time() < until:
        # Another cancel does not shorten this: nobody else knows of the run yet.
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({start}, timeout=until - loop.time())
    if not start.done():
        start.add_done_callback(_stop_started)
    elif not start.cancelled() and start.exception() is None:
        process = start.result()
        _stop(process)
        try:
            # It reads to the end: a full pipe pauses reading, and never sees its end.
            await asyncio.wait_for(process.communicate(), _REAP_SECONDS)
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
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _REAP_SECONDS + 1.0
    while loop.time() < deadline:
        stop_running()
        if not (_RUNNING or _LAUNCHING or any(not task.done() for task in tasks)):
            return
        await asyncio.sleep(0.02)


#: The locked core resolves a group it classes INTERNAL (config, delegation, models)
#: only with this switch on; the TUI runs its own customer list, so its onex runs set it.
_CORE_SURFACE_SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"


# L1: the switch is on only while at least one in-TUI command runs, and the
# value it replaced comes back after the last one, so child processes started
# later inherit the environment as it was.
_SURFACE_LOCK = threading.Lock()
_SURFACE_USERS = 0
_SURFACE_BEFORE: str | None = None


def _surface_on() -> None:
    global _SURFACE_USERS, _SURFACE_BEFORE
    with _SURFACE_LOCK:
        if _SURFACE_USERS == 0:
            _SURFACE_BEFORE = os.environ.get(_CORE_SURFACE_SWITCH)
            os.environ[_CORE_SURFACE_SWITCH] = "1"
        _SURFACE_USERS += 1


def _surface_off() -> None:
    global _SURFACE_USERS
    with _SURFACE_LOCK:
        _SURFACE_USERS -= 1
        if _SURFACE_USERS == 0:
            if _SURFACE_BEFORE is None:
                os.environ.pop(_CORE_SURFACE_SWITCH, None)
            else:
                os.environ[_CORE_SURFACE_SWITCH] = _SURFACE_BEFORE


async def on_daemon_thread[T](call: Callable[[], T]) -> T:
    """Run ``call`` on a daemon thread and await what it returns.

    asyncio.to_thread uses the loop's default executor, which is joined when
    the loop closes, so a read that hangs (a network call with a timeout)
    would hold a quit. A daemon thread is never joined: Esc ends the wait, and
    a quit ends the program, whatever the thread is doing.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def hand_back(settle: Callable[[], None]) -> None:
        if not done.done():
            settle()

    def run() -> None:
        try:
            result = call()
        except BaseException as error:  # handed to the awaiting task
            failure = error
            with contextlib.suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(
                    hand_back, lambda: done.set_exception(failure)
                )
            return
        with contextlib.suppress(RuntimeError):  # the loop has closed
            loop.call_soon_threadsafe(hand_back, lambda: done.set_result(result))

    threading.Thread(target=run, name="onex-in-tui", daemon=True).start()
    return await done


def _env() -> dict[str, str]:
    return {**os.environ, _CORE_SURFACE_SWITCH: "1"}


def _input(stdin: str | TaskContext | None) -> bytes | None:
    """What a run reads on its standard input."""
    if isinstance(stdin, TaskContext):
        stdin = stdin.to_text()
    return None if stdin is None else stdin.encode()


#: Loading a command is not safe from two threads at once: omnibase_core's lazy
#: group checks, loads, then deletes the entry, so the second loader raises
#: KeyError (seen 2026-12-15, OMN-27629). Loading is serialized; running is not.
_LOAD_LOCK = threading.Lock()


def _load_first(root: click.Group, name: str) -> None:
    """Load ``onex <name>`` once, under the lock, before any thread runs it."""
    with _LOAD_LOCK, click.Context(root, info_name="onex") as ctx:
        root.get_command(ctx, name)


#: The longest line a run may tell: a long answer, and then some.
_LONGEST_LINE = 16 * 1024 * 1024


async def _each_line(
    stream: asyncio.StreamReader | None, emit: Callable[[str], None]
) -> list[str]:
    """What a run writes to one of its pipes; ``emit`` gets each line as it comes."""
    assert stream is not None
    lines: list[str] = []
    async for raw in stream:
        lines.append(raw.decode(errors="replace").rstrip("\n"))
        emit(lines[-1])
    return lines


@contextlib.asynccontextmanager
async def _listening(
    hear: Callable[[RunProgress], None] | None,
) -> AsyncIterator[io.FileIO | None]:
    """The end of a pipe for a run to tell its steps to; ``hear`` gets each (AC197)."""
    if hear is None:
        yield None
        return
    told = asyncio.StreamReader(limit=_LONGEST_LINE)

    async def listen() -> None:
        with contextlib.suppress(ValueError):  # a line longer than the longest
            async for line in told:
                now = from_line(line)
                if now is not None:
                    hear(now)

    ends = os.pipe()
    with io.FileIO(ends[0]) as ours, io.FileIO(ends[1], "w") as its:
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(told), ours
        )
        ear = asyncio.create_task(listen())
        try:
            yield its
            # Its last lines; a program it left behind can hold the pipe open.
            await asyncio.wait({ear}, timeout=_DRAIN_SECONDS)
        finally:
            ear.cancel()
            transport.close()


class HandlerOnexCommand:
    """Runs the installed `onex` beside this interpreter, as a user would."""

    def __init__(self, root: click.Group | None = None) -> None:
        self._onex = onex_argv()
        self._root = root

    def _runs_here(
        self, argv: tuple[str, ...], stdin: str | TaskContext | None
    ) -> bool:
        """Whether this command runs inside the TUI (see the module note)."""
        if SEPARATE_RUNS.get():
            return False
        return stdin is None and any(
            argv[: len(path)] == path for path in tui_design().in_process
        )

    def _invoke(self, argv: tuple[str, ...], out: io.StringIO, err: io.StringIO) -> int:
        """Run one onex command here, in the calling worker thread, as `onex`
        would: its output goes to ``out`` and ``err``, its exit to the return."""
        _route_in()
        _ROUTE.out, _ROUTE.err = out, err
        try:
            _surface_on()
            root = self._root
            if root is None:
                from omnibase_core.cli.cli_commands import cli

                root = cli
            try:
                if argv and not argv[0].startswith("-"):
                    _load_first(root, argv[0])
                with root.make_context("onex", list(argv)) as ctx:
                    root.invoke(ctx)
                return 0
            except click.exceptions.Exit as done:
                return done.exit_code
            except click.Abort:
                err.write("Aborted!\n")
                return 1
            except click.ClickException as error:
                err.write(f"Error: {error.format_message()}\n")
                return error.exit_code
            except SystemExit as leave:
                # L2: sys.exit("message") prints its message, as the CLI does.
                if isinstance(leave.code, str):
                    err.write(f"{leave.code}\n")
                return _exit_code(leave.code)
            except Exception:
                err.write(traceback.format_exc())
                return 1
        finally:
            _ROUTE.out = _ROUTE.err = None
            _route_out()
            _surface_off()

    @contextlib.asynccontextmanager
    async def _run(
        self,
        argv: tuple[str, ...],
        stdin: str | TaskContext | None,
        stderr: int,
        tells: io.FileIO | None = None,
    ) -> AsyncIterator[asyncio.subprocess.Process]:
        """One onex run in its own session. A cancel at any moment ends all of it, also
        while it is being started: its start is in ``_LAUNCHING`` until it is handed
        back, and the run in ``_RUNNING`` from then on. ``tells`` is the pipe it gets
        for its steps; it is closed here."""
        start = asyncio.Task(
            asyncio.create_subprocess_exec(
                *self._onex,
                *argv,
                stdin=asyncio.subprocess.DEVNULL
                if stdin is None
                else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
                start_new_session=True,
                env=_env()
                # Esc ends the run's process group, so the run stays in it.
                | (in_this_process() if argv[:1] == ("delegate",) else {})
                | ({} if tells is None else {LISTENER: str(tells.fileno())})
                | ({ON_STDIN: "1"} if isinstance(stdin, TaskContext) else {}),
                pass_fds=() if tells is None else (tells.fileno(),),
            ),
            # The process is made here and now, while ``tells`` is open.
            loop=asyncio.get_running_loop(),
            eager_start=True,
        )
        _LAUNCHING.add(start)
        if tells is not None:
            tells.close()
        try:
            process = await asyncio.shield(start)
            _RUNNING[start] = process
            _LAUNCHING.discard(start)
            yield process
        except asyncio.CancelledError:
            await _reap(start)
            raise
        finally:
            _LAUNCHING.discard(start)
            _RUNNING.pop(start, None)

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        if self._runs_here(argv, stdin):
            merged = io.StringIO()  # one stream, as the subprocess merges stderr
            code = await on_daemon_thread(lambda: self._invoke(argv, merged, merged))
            for line in merged.getvalue().splitlines():
                emit(line)
            return code
        async with self._run(argv, stdin, asyncio.subprocess.STDOUT) as process:
            if stdin is not None and process.stdin is not None:
                process.stdin.write(stdin.encode())
                await process.stdin.drain()
                process.stdin.close()
            await _each_line(process.stdout, emit)
            # A run can close its output and go on: the wait is cancellable too.
            return await process.wait()

    async def capture(
        self, argv: tuple[str, ...], stdin: str | TaskContext | None = None
    ) -> tuple[int, str, str]:
        if self._runs_here(argv, stdin):
            said, complained = io.StringIO(), io.StringIO()
            code = await on_daemon_thread(lambda: self._invoke(argv, said, complained))
            return code, said.getvalue(), complained.getvalue()
        async with self._run(argv, stdin, asyncio.subprocess.PIPE) as process:
            out, err = await process.communicate(_input(stdin))
            return (
                await process.wait(),
                out.decode(errors="replace"),
                err.decode(errors="replace"),
            )

    async def capture_live(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | TaskContext | None = None,
        hear: Callable[[RunProgress], None] | None = None,
    ) -> tuple[int, str, str]:
        """Like ``capture``, but each stderr line is heard as the command writes it,
        and each step of a task as it takes it."""
        async with (
            _listening(hear) as tells,
            self._run(argv, stdin, asyncio.subprocess.PIPE, tells) as process,
        ):
            assert process.stdout is not None
            given = _input(stdin)
            if given is not None and process.stdin is not None:
                # A run that ends without reading it says why by itself.
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    process.stdin.write(given)
                    await process.stdin.drain()
                process.stdin.close()
            out, said = await asyncio.gather(
                process.stdout.read(), _each_line(process.stderr, emit)
            )
            return await process.wait(), out.decode(errors="replace"), "\n".join(said)

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return subprocess.run([*self._onex, *argv], check=False, env=_env()).returncode
