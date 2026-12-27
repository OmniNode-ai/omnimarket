# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a slow ``onex scm`` write is doing, said on stderr while it does it (OMN-19998).

A caller that waited minutes on a silent ``pr-create`` could not tell a check on its own host from a command already
sent, cut the call, and did not know whether a pull request would follow. The step is named every
``slow_note_every_s`` seconds of the duplicate check's contract, so a quick call prints nothing. The wait itself is ``while_checking``, the one the model checks use.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final

import click

from omnimarket.handlers.model_check_progress import while_checking

#: The step before the command: a call stopped here has written nothing.
CHECKING: Final[str] = (
    "checking the open pull requests and live claims for a duplicate; nothing has been sent"
)


def waiting_for(correlation_id: object) -> str:
    """The step after the command: it may run even when the caller stops waiting."""
    return (
        f"sending the command and waiting for its answer (correlation {correlation_id}); it may still run if this "
        "call is stopped, so look for its result before asking again"
    )


def with_slow_note[Answer](
    work: Callable[[], Answer], *, verb: str, doing: str, every_s: float
) -> Answer:
    """``work()``, naming the step it is in after every ``every_s`` seconds of it."""
    started = time.monotonic()

    def say(_still_checking: str) -> None:
        seconds = time.monotonic() - started
        click.echo(f"onex scm {verb}: {doing}, {seconds:.0f} s so far", err=True)

    answer: Answer = while_checking(work, say, every_s)
    return answer


__all__ = ["CHECKING", "waiting_for", "with_slow_note"]
