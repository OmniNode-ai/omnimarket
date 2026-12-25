# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process a model call runs in, copied from one that has its code loaded (OMN-26620 AC198).

On macOS a copy of the onex process itself crashes in its first system call, because
system libraries have already run in it (OMN-13842). So each model call started a
fresh Python, and that loaded the same code again, for every model that was tried.
``onex delegate`` now has that code loaded in a second process while it starts up
itself. The second process calls nothing and has one thread, so a copy of it is
safe, and each model call runs in such a copy.

The first copy only makes the system calls a model call needs. When it does not
survive them, when the second process has a second thread, or when it cannot be
started, a model call starts a fresh Python as before.

The second process writes nowhere. A copy is given the environment and the outputs
the run has when it asks a model, as a fresh Python would be.

Neither of them takes any code from the folder the run was started in.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.resources import files
from multiprocessing import forkserver, get_context, reduction, util
from typing import Any, Final

import yaml

__all__ = [
    "LOADED_AHEAD",
    "SecondProcess",
    "load_ahead",
    "loaded_context",
    "second_process",
    "settled",
    "start",
]

#: What the second process loads.
LOADED_AHEAD: tuple[str, ...] = (
    "omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call",
    "omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch",
    "omnimarket.nodes.node_onex_sign_in_effect.launcher",
)
#: Loaded after those: it notes whether one of them started a second thread.
_LOADED_LAST: Final = "omnimarket.handlers.model_process_loaded"

_BOUNDS: Final = yaml.safe_load(
    (files("omnimarket.handlers") / "contract.yaml").read_text(encoding="utf-8")
)["model_process"]
#: How long a model call waits for the second process, in seconds. The slowest start
#: seen on a Mac took about 18 (OMN-14883).
_LOAD_SECONDS: Final = float(_BOUNDS["load_seconds"])
#: How long the first copy may take for its system calls, in seconds.
_COPY_SECONDS: Final = float(_BOUNDS["copy_seconds"])
#: The numbers of a process's two outputs, the answer's and the one for messages.
_OUTPUTS: Final = (1, 2)
#: The environment name that keeps Python from looking for code where it is started.
_SAFE_PATH: Final = "PYTHONSAFEPATH"


@dataclass
class SecondProcess:
    """The second process of a run: when it was started, and whether it can be copied."""

    started: float
    settled: threading.Event = field(default_factory=threading.Event)
    context: Any = None


#: The second process of this run. None: it has none.
second_process: ContextVar[SecondProcess | None] = ContextVar(
    "second_process", default=None
)


def load_ahead() -> None:
    """Have the code of a model call loaded in a second process, on macOS. Returns at once."""
    if sys.platform != "darwin" or second_process.get() is not None:
        return
    context = get_context("forkserver")
    context.set_forkserver_preload([*LOADED_AHEAD, _LOADED_LAST])
    try:
        with _writing_nowhere(), _no_code_from_here():
            forkserver.ensure_running()
    except OSError:  # its socket has no room, or no process can be started
        return
    second = SecondProcess(time.monotonic())
    second_process.set(second)
    first_copy = threading.Thread(
        target=_try_a_copy,
        args=(second, context),
        name="onex-model-process",
        daemon=True,
    )
    first_copy.start()
    # Below 0: once Python has ended the model calls that are still under way.
    util.Finalize(None, _over, args=(first_copy,), exitpriority=-1)


def _over(first_copy: threading.Thread) -> None:
    """The run ends, and its second process with it, however far that has got.

    Python waits at its very end until no process holds a certain pipe any more, and a
    copy that is asked for is handed it. So a second process that still loads would keep
    the run until it has loaded, and a copy that never hears what to do, for ever.
    """
    server = vars(forkserver)["_forkserver"]  # multiprocessing keeps it to itself
    with vars(server)["_lock"]:
        # Python would start it again for a copy that is asked for after this.
        server.ensure_running = lambda: None
        with contextlib.suppress(ProcessLookupError, TypeError):  # it has ended already
            os.kill(vars(server)["_forkserver_pid"], signal.SIGKILL)
    first_copy.join(_COPY_SECONDS)


def _open_outputs() -> tuple[int, ...]:
    """The outputs this process has now."""
    found = []
    for number in _OUTPUTS:
        with contextlib.suppress(OSError):  # closed, as with ``2>&-``
            os.fstat(number)
            found.append(number)
    return tuple(found)


@contextlib.contextmanager
def _writing_nowhere() -> Iterator[None]:
    """What starts now gets no output of this run.

    It would keep them open while it loads its code, and whoever reads the output of a
    run that has already ended would wait for it.
    """
    kept: list[tuple[int, int]] = []
    nowhere = os.open(os.devnull, os.O_WRONLY)  # gets the number of a closed output
    os.set_inheritable(nowhere, True)
    try:
        for number in _OUTPUTS:
            kept.append((number, os.dup(number)))
            os.dup2(nowhere, number)
        yield
    finally:
        for number, own in kept:
            os.dup2(own, number)
            os.close(own)
        os.close(nowhere)


@contextlib.contextmanager
def _no_code_from_here() -> Iterator[None]:
    """A Python that starts now takes no code from the folder it is started in.

    multiprocessing starts it with ``-c``, so it looks there first: in a project with a
    ``signal.py`` that file was run in place of Python's own, and no model answered.
    """
    was = os.environ.get(_SAFE_PATH)
    os.environ[_SAFE_PATH] = "1"
    try:
        yield
    finally:
        if was is None:
            del os.environ[_SAFE_PATH]
        else:
            os.environ[_SAFE_PATH] = was


def _try_a_copy(second: SecondProcess, context: Any) -> None:
    """Note whether a copy of the second process survives the system calls of a model call."""
    try:
        # It ended while it loaded: macOS and Linux have different errors for that.
        with contextlib.suppress(OSError, EOFError, RuntimeError):
            here, there = context.Pipe(duplex=False)
            copy = context.Process(target=_system_calls, args=(there,), daemon=True)
            copy.start()  # returns once the second process has loaded its code
            there.close()
            if here.poll(_COPY_SECONDS) and here.recv() is True:
                second.context = context
            else:
                copy.kill()
            second.settled.set()
            copy.join()
    finally:
        second.settled.set()


def _system_calls(answer: Any) -> None:
    """In a copy: ask macOS for the proxies and for an address, as a model call does."""
    import urllib.request

    from omnimarket.handlers.model_process_loaded import ONE_THREAD

    if ONE_THREAD:
        urllib.request.getproxies()
        with contextlib.suppress(OSError):  # a name that is not found stops no copy
            socket.getaddrinfo(_BOUNDS["lookup_host"], None)
    answer.send(ONE_THREAD)


async def settled() -> None:
    """Wait until it is known whether the second process can be copied, if there is one."""
    second = second_process.get()
    while (
        second is not None
        and not second.settled.is_set()
        and time.monotonic() - second.started < _LOAD_SECONDS
    ):
        await asyncio.sleep(_BOUNDS["settle_poll_seconds"])


def loaded_context() -> Any:
    """The start method that copies the second process, or None when there is none to copy."""
    second = second_process.get()
    return None if second is None else second.context


def start(
    context: Any, target: Callable[..., None], args: tuple[Any, ...]
) -> tuple[Any, Any]:
    """Start ``target`` in a process of ``context``, with ``args`` and a queue it answers in.

    It gets this run's outputs and environment: a copy has those of the second process,
    and a run sets where it keeps its files and where its parts write after that. Returns
    the process and the queue.
    """
    forks = context.get_start_method() == "fork"  # it is this process, copied
    environment = dict(os.environ)
    with contextlib.nullcontext() if forks else _no_code_from_here():
        answers = context.Queue()  # it starts a Python too, one that keeps count of it
        args = (*args, answers)
        if not forks:
            copied = context is loaded_context()
            outputs = tuple(_Output(number) for number in _open_outputs() if copied)
            target, args = _as_this_run_is, (outputs, environment, target, args)
        process = context.Process(target=target, args=args, daemon=True)
        process.start()
    return process, answers


class _Output:
    """One of this process's outputs. A copy that is sent it writes there from then on."""

    def __init__(self, number: int) -> None:
        self._number = number

    def __reduce__(self) -> tuple[Callable[[int, Any], None], tuple[int, Any]]:
        return _write_there, (self._number, reduction.DupFd(self._number))


def _write_there(number: int, sent: Any) -> None:
    """In a copy: use the output that was ``sent`` as output ``number``."""
    own = sent.detach()
    os.dup2(own, number)
    os.close(own)


def _as_this_run_is(
    _outputs: tuple[None, ...],
    environment: dict[str, str],
    target: Callable[..., None],
    args: tuple[Any, ...],
) -> None:
    """There, with its outputs in place: take over ``environment``, then run ``target``."""
    os.environ.clear()
    os.environ.update(environment)
    target(*args)
