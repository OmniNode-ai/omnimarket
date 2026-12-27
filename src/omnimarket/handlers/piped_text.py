# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Text piped into onex goes along with a task when its line asks for it (OMN-26620 AC208).

``git diff | onex "review this" -`` sends the diff with the question. The text goes to the
model whole or the task is refused, and it is not kept with the run.

Without the ``-`` nothing is taken. A script that reads a file line by line, and ``ssh``,
give every program they start the rest of their own input. That looks like a pipe that is
meant for onex, and a provider would charge for text that nobody asked to send.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
from collections.abc import Sequence
from typing import Final

import click

from omnimarket.handlers import task_context

__all__ = ["NOT_SENT", "READ_BY_A_PROGRAM", "TOO_LONG", "take", "waits"]

#: The flags of a script that reads what a task prints: it gets nothing else.
READ_BY_A_PROGRAM: Final = frozenset({"--json", "--result-only"})
#: After this many seconds a person is told what onex waits for.
_PATIENCE: Final = 3.0

NOT_SENT: Final = (
    'The piped text is not sent. To send it too, add a dash: onex "review this" -'
)
TOO_LONG: Final = (
    "The task is too long for your models. Send the part that matters, for example with "
    "grep or tail."
)
_WAITING: Final = "Waiting for the piped text. Press ctrl+c to stop."
_NOTHING: Final = (
    "Nothing was piped in, so the task was not sent. "
    "Pipe the text in, or leave out the dash."
)
_TOO_LARGE: Final = (
    "The piped text is larger than {most} KB, the most that goes along with a task. "
    "Pipe in the part that matters, for example with grep or tail."
)
_NOT_TEXT: Final = "What was piped in is not text, so the task was not sent."
_REPLACED: Final = " Its characters that are not UTF-8 were replaced."


def waits() -> bool:
    """Whether text stands on the input; none of it is taken. A file that somebody began
    to read, as a script does line by line, is theirs."""
    try:
        source = sys.stdin.fileno()
        kind = os.fstat(source)
        if stat.S_ISREG(kind.st_mode):
            return kind.st_size > 0 and os.lseek(source, 0, os.SEEK_CUR) == 0
        if not stat.S_ISFIFO(kind.st_mode):
            return False
        import fcntl
        import termios

        return any(fcntl.ioctl(source, termios.FIONREAD, bytes(4)))
    except (AttributeError, ImportError, OSError, ValueError):
        return False  # no input, or a stand-in for one


def _read(most: int, *, person: bool) -> bytes:
    """What is piped in, up to ``most`` of it; nothing at a terminal."""
    if sys.stdin is None or sys.stdin.isatty():
        return b""
    tells = threading.Timer(_PATIENCE, click.echo, (_WAITING,), {"err": True})
    if person:
        tells.start()
    try:
        return sys.stdin.buffer.read(most)
    except OSError:  # an input that cannot be read gives nothing
        return b""
    finally:
        tells.cancel()


def take(args: Sequence[str], *, person: bool) -> None:
    """Send what is piped in along with the task of ``args``, and say so.

    Raises:
        click.UsageError: it cannot go along; exit code 2, and no model is asked.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_prompt_size_bound import (
        load_prompt_size_bound,
    )

    most = load_prompt_size_bound().max_prompt_bytes
    # One more than may go along: some programs never end.
    read = _read(most + 1, person=person)
    if not read.strip():
        raise click.UsageError(_NOTHING)
    if len(read) > most:
        raise click.UsageError(_TOO_LARGE.format(most=most // 1024))
    if 0 in read:
        raise click.UsageError(_NOT_TEXT)
    text = read.decode("utf-8", errors="replace")
    replaced = _REPLACED if text.encode() != read else ""
    task_context.add(text)
    if person or not READ_BY_A_PROGRAM & set(args):
        lines = len(text.splitlines())
        said = "The piped line goes" if lines == 1 else f"The {lines} piped lines go"
        click.echo(f"{said} along.{replaced}", err=True)
