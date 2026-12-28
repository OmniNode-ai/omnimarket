# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the time of one ledger append goes (OMN-20275).

The serve's completion line carried one duration for the whole database step, so a slow spell could not be laid
to the connection, the lock, a read, the judge or the write. The host makes one record per command, the handler
and the store add to it from the append thread, and the host writes it on that line. It holds stage names and
numbers only: never a row, a principal or a connection string.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar

# The order the stages are written in; a stage that did not run is left out.
APPEND_STAGES = (
    "connect",
    "lock",
    "lookup",
    "window",
    "history",
    "judge",
    "insert",
    "commit",
    "hand_on",
)


class AppendStageTimes:
    """The stages of one command, each counted without the stages inside it, so they add up."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seconds: dict[str, float] = {}
        self._inside: list[float] = []
        self.connections = 0
        self.reopened = 0

    @contextlib.contextmanager
    def stage(self, name: str) -> Iterator[None]:
        started = self._clock()
        self._inside.append(0.0)
        try:
            yield
        finally:
            took = self._clock() - started
            inner = self._inside.pop()
            self._seconds[name] = self._seconds.get(name, 0.0) + took - inner
            if self._inside:
                self._inside[-1] += took

    def milliseconds(self) -> dict[str, int]:
        return {
            name: round(self._seconds[name] * 1000)
            for name in APPEND_STAGES
            if name in self._seconds
        }

    def describe(self) -> str:
        stages = ",".join(f"{k}:{v}" for k, v in self.milliseconds().items())
        return (
            f"connections={self.connections} reopened={self.reopened} "
            f"stages_ms={stages or '-'}"
        )


_current: ContextVar[AppendStageTimes | None] = ContextVar(
    "work_ledger_append_stage_times", default=None
)


@contextlib.contextmanager
def recording(times: AppendStageTimes) -> Iterator[None]:
    """Count the stages this thread runs from here on into ``times``."""
    token = _current.set(times)
    try:
        yield
    finally:
        _current.reset(token)


def current() -> AppendStageTimes | None:
    return _current.get()


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    """Time the block as ``name``; outside a recording it only runs the block."""
    times = _current.get()
    if times is None:
        yield
        return
    with times.stage(name):
        yield


def count_connection() -> None:
    times = _current.get()
    if times is not None:
        times.connections += 1


def count_reopen() -> None:
    times = _current.get()
    if times is not None:
        times.reopened += 1
