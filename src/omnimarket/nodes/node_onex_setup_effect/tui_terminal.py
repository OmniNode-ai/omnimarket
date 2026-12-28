# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The terminal the onex TUI draws on, whose window may close at any time (OMN-26620 AC186).

Textual draws from a thread of its own, which ends at the first write its terminal
refuses. The queue in front of that thread then fills, the next drawing waits for
ever, and onex goes on with its window closed. It also went on in a terminal that sends
no signal when it closes, as those of GNU screen do on a Mac.
"""

from __future__ import annotations

import contextlib
import select
import signal
import threading
import time
from collections.abc import Callable
from typing import Any

from textual.drivers.linux_driver import LinuxDriver


class _Terminal:
    """Takes every drawing; one that a closed window refuses is dropped."""

    def __init__(self, terminal: Any) -> None:
        self._terminal = terminal

    def write(self, text: str) -> None:
        with contextlib.suppress(OSError):
            self._terminal.write(text)

    def flush(self) -> None:
        with contextlib.suppress(OSError):
            self._terminal.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._terminal, name)


#: How often the terminal is asked whether its window is still open.
_LOOK_SECONDS = 0.5


class TerminalDriver(LinuxDriver):
    """Textual's own driver, drawing on a ``_Terminal``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        terminal: Any = _Terminal(self._file)
        self._file = terminal

    def watch_window(self, closed: Callable[[], None]) -> None:
        """Have ``closed`` called soon after the window is gone, in a thread of its own:
        the TUI may be busy for seconds, and some terminals send no signal at all."""

        def look() -> None:
            terminal = select.poll()
            terminal.register(self.fileno, select.POLLHUP)  # by name: a Mac needs that
            while not any(said & select.POLLHUP for _, said in terminal.poll(0)):
                time.sleep(_LOOK_SECONDS)
            closed()

        signal.signal(signal.SIGALRM, signal.SIG_DFL)  # it ends onex, see end_after
        threading.Thread(target=look, name="onex-window", daemon=True).start()


def end_after(seconds: int) -> None:
    """Have the system end this program after ``seconds``, whatever it waits for.

    A normal end waits for every thread, also for one that waits for a model
    server that does not answer. A timer of our own would stop with Python. An end
    that is already nearer stays: a closed window can tell of itself more than once.
    """
    if not 0 < signal.getitimer(signal.ITIMER_REAL)[0] < seconds:
        signal.setitimer(signal.ITIMER_REAL, seconds)


__all__ = ["TerminalDriver", "end_after"]
