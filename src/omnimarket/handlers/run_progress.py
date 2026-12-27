# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a running task tells whoever started it: the step, the model, the answer so far
(OMN-26620 AC196, AC197).

``onex delegate`` prints nothing before its answer has passed the quality check. The onex
TUI opens a pipe for each task and names it in the task's environment. The task writes one
JSON line there for each step it takes, and for the answer as it grows. The lines hold the
answer, so none of this is written to a file. Without a listener nothing is told, and a
listener that is gone, or slower than the model, never holds up or fails a task.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import stat
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from typing import Final, Literal, get_args

__all__ = [
    "LISTENER",
    "RunProgress",
    "Step",
    "connect",
    "from_line",
    "heard",
    "show_as",
    "tell",
    "wrote",
]

#: The environment name under which a listener gives the number of its pipe.
LISTENER: Final = "ONEX_RUN_PROGRESS_FD"

Step = Literal["choosing", "asking", "thinking", "writing", "checking"]

#: How long a line may wait for a listener that is behind, in seconds.
_PATIENCE: Final = 0.05


@dataclass(frozen=True)
class RunProgress:
    """Where a task is now."""

    step: Step
    #: The model that is asked, writes, or is checked.
    model: str | None = None
    #: What of its answer is written.
    text: str = ""
    #: The tokens of the answer, and whether that is an estimate.
    tokens: int | None = None
    about: bool = False


class _Listener:
    """The pipe to whoever started this run, and what was told last."""

    def __init__(self, pipe: int) -> None:
        self._pipe: int | None = pipe
        # What is left of a line that did not fit, and the newest line after it.
        self._begun = self._next = b""
        self.now = RunProgress("choosing")
        #: What of the text a model has written is its answer; None: it still thinks.
        self.answer_in: Callable[[str], str | None] = str

    @property
    def there(self) -> bool:
        return self._pipe is not None

    def hear(self, now: RunProgress) -> None:
        self.now = now
        if self._pipe is None:
            return
        self._next = json.dumps(asdict(now)).encode() + b"\n"
        try:
            # One that is behind gets the rest with the next line, and only the newest.
            while self._begun or self._next:
                if not select.select([], [self._pipe], [], _PATIENCE)[1]:
                    return
                if not self._begun:
                    self._begun, self._next = self._next, b""
                self._begun = self._begun[os.write(self._pipe, self._begun) :]
        except (OSError, ValueError):  # nobody reads any more
            self._pipe = None


#: Who hears the steps of this run. None: nobody, as for a task typed in a terminal.
_listener: ContextVar[_Listener | None] = ContextVar("run_listener", default=None)


def connect() -> None:
    """Take the listener's pipe from the environment, so no program of this run gets it."""
    _listener.set(None)
    named = os.environ.pop(LISTENER, "")
    if not named.isdecimal():
        return
    pipe = int(named)
    with contextlib.suppress(OSError):  # no such pipe
        if stat.S_ISFIFO(os.fstat(pipe).st_mode):
            os.set_inheritable(pipe, False)
            os.set_blocking(pipe, False)
            _listener.set(_Listener(pipe))


def _listening() -> _Listener | None:
    """Whoever listens and has not gone."""
    listener = _listener.get()
    return listener if listener is not None and listener.there else None


def heard() -> bool:
    """Whether anyone listens."""
    return _listening() is not None


def show_as(answer_in: Callable[[str], str | None]) -> None:
    """How to find the answer in what a model has written so far; None: it still thinks."""
    if (listener := _listening()) is not None:
        listener.answer_in = answer_in


def tell(
    step: Step,
    *,
    model: str | None = None,
    text: str | None = None,
    tokens: int | None = None,
    about: bool = False,
) -> None:
    """Say that ``step`` has begun. A model that is asked has no text and no tokens yet;
    after that, what is not given stays as it was."""
    if (listener := _listening()) is None:
        return
    was = listener.now
    if step in ("choosing", "asking"):
        was = RunProgress(step, model)
    now = replace(was, step=step, model=model or was.model)
    if text is not None:
        now = replace(now, text=text)
    if tokens is not None:
        now = replace(now, tokens=tokens, about=about)
    listener.hear(now)


def wrote(written: str, tokens: int, *, about: bool) -> None:
    """Say what the model has written so far; before its first word it thinks."""
    if (listener := _listening()) is None:
        return
    text = listener.answer_in(written) if written else None
    step: Step = "thinking" if text is None else "writing"
    tell(step, text=text or "", tokens=tokens, about=about)


def from_line(line: bytes | str) -> RunProgress | None:
    """What one line of the pipe says, or None when it is no such line."""
    try:
        said = json.loads(line)
        now = RunProgress(**said)
    except (TypeError, ValueError):
        return None
    return now if now.step in get_args(Step) else None
