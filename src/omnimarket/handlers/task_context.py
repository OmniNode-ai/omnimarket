# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What goes to the model with a task, besides the task's own words (OMN-26620 AC201, AC202).

A follow-up such as "make it shorter" says nothing without the task before it. The onex TUI
gives the run of a follow-up the tasks answered before it, and any run the files the person
chose and the text they pasted (AC207), on the run's standard input: every account on the
computer can list a program's arguments, and a file would stay behind. A task typed in a
terminal gets the text piped in with it when its line asks for that (``piped_text``, AC208).
Earlier answers go to a model the person runs, or back to the provider that gave all of
them, and to no other.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from threading import Event
from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "FEWER",
    "LEFT_OUT",
    "ON_STDIN",
    "STAYS",
    "ChosenFile",
    "Exchange",
    "Passage",
    "StatedPrompt",
    "TaskContext",
    "add",
    "checks_for_run",
    "claim_checks",
    "connect",
    "fitting",
    "given",
    "say_too_long",
    "server_in",
    "state_claim_source",
    "was_too_long",
    "with_context",
    "with_texts",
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
class Passage:
    """Text that belongs to the task: pasted where ``mark`` stands in the task's words, or
    piped in with it."""

    text: str
    mark: str = ""


@dataclass(frozen=True)
class TaskContext:
    """The tasks answered before this one, oldest first, and what came with this one.

    ``answered_at`` is the server that gave all of those answers (``server_in``); it is
    empty when more than one did."""

    earlier: tuple[Exchange, ...] = ()
    files: tuple[ChosenFile, ...] = ()
    texts: tuple[Passage, ...] = ()
    answered_at: str = ""

    def __bool__(self) -> bool:
        return bool(self.earlier or self.files or self.texts)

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
            tuple(Passage(**one) for one in said.get("texts", ())),
            said.get("answered_at", ""),
        )
    except (AttributeError, TypeError, ValueError):
        return TaskContext()
    parts: list[Exchange | ChosenFile | Passage] = [
        *context.earlier,
        *context.files,
        *context.texts,
    ]
    words = [context.answered_at]
    words += [value for part in parts for value in asdict(part).values()]
    return context if all(isinstance(word, str) for word in words) else TaskContext()


#: What this run was given with its task.
_given: ContextVar[TaskContext | None] = ContextVar("task_context", default=None)
#: Set once no model of this run takes a task that long.
_refused: ContextVar[Event | None] = ContextVar("task_too_long", default=None)


def connect() -> None:
    """Take what this run was given; the programs it starts are not told of it."""
    told = bool(os.environ.pop(ON_STDIN, ""))
    _given.set(_from_text(sys.stdin.buffer.read()) if told and sys.stdin else None)
    _refused.set(Event())


def say_too_long() -> None:
    """Tell whoever started this run that its task was too long for every model."""
    if (refused := _refused.get()) is not None:
        refused.set()


def was_too_long() -> bool:
    """Whether the task of this run was too long for every model."""
    refused = _refused.get()
    return refused is not None and refused.is_set()


def add(text: str) -> None:
    """Give this run ``text`` too, which was piped in with its task."""
    now = given()
    _given.set(replace(now, texts=(*now.texts, Passage(text))))


def given() -> TaskContext:
    """What this run was given with its task."""
    if ON_STDIN in os.environ:  # started from a source folder: no launcher took it
        connect()
    return _given.get() or TaskContext()


def _block(text: str) -> str:
    """``text`` between marks that it does not hold itself."""
    longest = max(map(len, re.findall(r"`+", text)), default=0)
    marks = "`" * max(4, longest + 1)
    return f"{marks}\n{text}\n{marks}"


def _said(passage: Passage) -> str:
    place = f"pasted into the task at {passage.mark}" if passage.mark else "piped in"
    return f"The text {place}:\n{_block(passage.text)}"


def with_texts(task: str, context: TaskContext) -> str:
    """An answered ``task`` for the one after it: its words, and the text that is part of
    them."""
    return "\n\n".join([task, *map(_said, context.texts)])


def with_context(task: str, context: TaskContext) -> str:
    """The words the model gets: the files, the tasks before this one, the text that came
    with it, and the task last."""
    parts = [
        f"A file of the project, {file.path}:\n{_block(file.text)}"
        for file in context.files
    ]
    parts += [
        f"An earlier task:\n{one.task}\nThe answer it got:\n{_block(one.answer)}"
        for one in context.earlier
    ]
    parts += map(_said, context.texts)
    return "\n\n".join([*parts, f"The task now:\n{task}"]) if parts else task


def state_claim_source(context: TaskContext) -> str | None:
    """The text alone that may support a state claim: every chosen file's text,
    then every passage's text, with one blank line between them, or None
    when there is neither."""
    if not context.files and not context.texts:
        return None
    return "\n\n".join(
        [file.text for file in context.files]
        + [passage.text for passage in context.texts]
    )


class StatedPrompt(str):
    """The words stated to the model, which also carry the facts given beside the task
    (``state_claim_source``), so that only the claim check reads those (OMN-21367)."""

    state_claim_source: str | None

    def __new__(cls, words: str, context: TaskContext) -> StatedPrompt:
        stated = super().__new__(cls, words)
        stated.state_claim_source = state_claim_source(context)
        return stated

    @classmethod
    def of_facts(cls, words: str, facts: str) -> StatedPrompt:
        """``words``, with facts that arrived named apart from them."""
        return cls(words, TaskContext(texts=(Passage(facts),)))


def claim_checks(
    asked: tuple[str, ...],
    declared: tuple[str, ...],
    output_kind: str | None,
    facts_given: bool,
    *,
    check_name: str,
    output_kinds: tuple[str, ...],
) -> tuple[str, ...]:
    """The checks that run, given whether facts came beside the task."""
    if not facts_given:
        return asked
    if check_name in asked:
        return asked
    if output_kind in output_kinds or check_name in declared:
        return (*asked, check_name)
    return asked


def checks_for_run(
    asked: tuple[str, ...],
    declared: tuple[str, ...],
    task_class: str,
    *,
    facts_given: bool | None = None,
) -> tuple[str, ...]:
    """``claim_checks`` for this run: the given facts, the class's declared output
    kind and the gate contract's ``claim_grounding`` rule."""
    # Imported here: onex starts without loading the grounding rules.
    from omnimarket.delegation.content_grounding import resolve_claim_grounding_policy
    from omnimarket.inference.task_class_authority import (
        _delegation_task_class_authority,
    )

    policy = resolve_claim_grounding_policy()
    entry = _delegation_task_class_authority().task_classes.get(task_class)
    features = None if entry is None else entry.complexity_contract
    return claim_checks(
        asked,
        declared,
        None if features is None else features.output_kind,
        state_claim_source(given()) is not None if facts_given is None else facts_given,
        check_name=policy.check_name,
        output_kinds=policy.given_facts_output_kinds,
    )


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
    the pasted texts and the files first, then the task just before it, whole or not at all,
    and older ones while all fit in ``earlier``."""

    def size(some: TaskContext) -> int:
        return length(with_context(task, some))

    kept = TaskContext(answered_at=context.answered_at)
    for text in context.texts:
        if size(more := replace(kept, texts=(*kept.texts, text))) <= most:
            kept = more
    for file in context.files:
        if size(more := replace(kept, files=(*kept.files, file))) <= most:
            kept = more
    for one in reversed(context.earlier):
        more = replace(kept, earlier=(one, *kept.earlier))
        older = size(TaskContext(earlier=more.earlier)) if kept.earlier else 0
        if size(more) > most or older > earlier:
            break
        kept = more
    return kept
