# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What goes to the model with a task, besides the task's own words (OMN-26620 AC201, AC202).

A follow-up such as "make it shorter" says nothing without the task before it. The onex TUI
gives the run of a follow-up the tasks answered before it, and any run the files the person
chose, on the run's standard input: every account on the computer can list a program's
arguments, and a file would stay behind. ``onex delegate`` typed in a terminal is given
nothing. Earlier answers go to a model the person runs, or back to the provider that gave
all of them, and to no other.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "FEWER",
    "LEFT_OUT",
    "ON_STDIN",
    "STAYS",
    "ChosenFile",
    "Exchange",
    "TaskContext",
    "connect",
    "fitting",
    "given",
    "server_in",
    "with_context",
]

#: Set for a run whose standard input holds a ``TaskContext``.
ON_STDIN: Final = "ONEX_TASK_CONTEXT_ON_STDIN"
#: What a run says when the answer before its task is too long for the server.
LEFT_OUT: Final = "The earlier answer is too long to send along; the task goes alone."
#: What it says when only the older ones are.
FEWER: Final = "Not all earlier answers fit; the oldest are left out."
#: The code a run carries when no model is left that may get the earlier answers.
STAYS: Final = "EARLIER_ANSWERS_STAY"


@dataclass(frozen=True)
class Exchange:
    """A task that was answered, and its answer."""

    task: str
    answer: str


@dataclass(frozen=True)
class ChosenFile:
    """A file of the project that the person chose, and what is in it."""

    path: str
    text: str


@dataclass(frozen=True)
class TaskContext:
    """The tasks answered before this one, oldest first, and the files chosen for it.

    ``answered_at`` is the server that gave all of those answers (``server_in``); it is
    empty when more than one did."""

    earlier: tuple[Exchange, ...] = ()
    files: tuple[ChosenFile, ...] = ()
    answered_at: str = ""

    def __bool__(self) -> bool:
        return bool(self.earlier or self.files)

    def to_text(self) -> str:
        return json.dumps(asdict(self))


def server_in(address: str) -> str:
    """The server that ``address`` names, one and the same for every path on it."""
    try:
        return urlsplit(address).netloc.rpartition("@")[2].lower()
    except ValueError:
        return ""


def _from_text(text: bytes) -> TaskContext:
    """What ``to_text`` wrote; nothing when it is not whole."""
    try:
        said = json.loads(text)
        context = TaskContext(
            tuple(Exchange(**one) for one in said.get("earlier", ())),
            tuple(ChosenFile(**one) for one in said.get("files", ())),
            said.get("answered_at", ""),
        )
    except (AttributeError, TypeError, ValueError):
        return TaskContext()
    parts: list[Exchange | ChosenFile] = [*context.earlier, *context.files]
    words = [context.answered_at]
    words += [value for part in parts for value in asdict(part).values()]
    return context if all(isinstance(word, str) for word in words) else TaskContext()


#: What this run was given with its task.
_given: ContextVar[TaskContext | None] = ContextVar("task_context", default=None)


def connect() -> None:
    """Take what this run was given; the programs it starts are not told of it."""
    told = os.environ.pop(ON_STDIN, "")
    _given.set(_from_text(sys.stdin.buffer.read()) if told and sys.stdin else None)


def given() -> TaskContext:
    """What this run was given with its task."""
    return _given.get() or TaskContext()


def _block(text: str) -> str:
    """``text`` between marks that it does not hold itself."""
    longest = max(map(len, re.findall(r"`+", text)), default=0)
    marks = "`" * max(4, longest + 1)
    return f"{marks}\n{text}\n{marks}"


def with_context(task: str, context: TaskContext) -> str:
    """The words the model gets: the files, the tasks before this one, and the task last."""
    parts = [
        f"A file of the project, {file.path}:\n{_block(file.text)}"
        for file in context.files
    ]
    parts += [
        f"An earlier task:\n{one.task}\nThe answer it got:\n{_block(one.answer)}"
        for one in context.earlier
    ]
    return "\n\n".join([*parts, f"The task now:\n{task}"]) if parts else task


def _bytes(text: str) -> int:
    return len(text.encode())


def fitting(
    context: TaskContext,
    task: str,
    most: int,
    earlier: int,
    length: Callable[[str], int] = _bytes,
) -> TaskContext:
    """As much of ``context`` as goes with ``task`` in ``most`` of what ``length`` counts:
    the files first, then the task just before it, whole or not at all, and older ones
    while all fit in ``earlier``."""

    def size(files: list[ChosenFile], tasks: list[Exchange]) -> int:
        return length(with_context(task, TaskContext(tuple(tasks), tuple(files))))

    files: list[ChosenFile] = []
    for file in context.files:
        if size([*files, file], []) <= most:
            files.append(file)
    kept: list[Exchange] = []
    for one in reversed(context.earlier):
        more = [one, *kept]
        if size(files, more) > most or (kept and size([], more) > earlier):
            break
        kept = more
    return replace(context, earlier=tuple(kept), files=tuple(files))
