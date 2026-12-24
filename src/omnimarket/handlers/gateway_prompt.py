# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words that go to OmniNode Cloud for a task, inside the limit its gateway declares.

The onex TUI gives a task the tasks answered before it and the files chosen for it
(OMN-26620 AC201, AC202). The gateway takes less text than a model here, and it counts
letters. ``onex cloud delegate`` typed in a terminal is given nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import click
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers import task_context

__all__ = ["TOO_LONG", "gateway_prompt"]

#: How the refusal of a task that is too long goes on; the gateway's limit follows.
TOO_LONG: Final = "this gateway's 'delegation-inference' contract declares a maximum of"


def gateway_prompt(task: str, limit: Callable[[], int | None], contracts: str) -> str:
    """``task`` with what was given with it, as far as the gateway takes it.

    Earlier tasks are left out, the oldest first. A chosen file never is. What is still too
    long is refused here, before the network: a customer who exceeds a declared limit should
    learn that from the limit, not from a round trip (OMN-18294). The refusal names both
    numbers: the limit alone does not tell how far over it the prompt is, and the size alone
    does not tell what it broke.

    ``limit`` answers None when the gateway does not say; then the gateway decides.
    """
    given, most = task_context.given(), limit()
    if given and most is not None:
        fits = task_context.fitting(given, task, most, most, len)
        earlier = fits.earlier if fits.files == given.files else ()
        if len(earlier) < len(given.earlier):
            said = task_context.FEWER if earlier else task_context.LEFT_OUT
            click.echo(said, err=True)
        given = task_context.TaskContext(earlier, given.files)
    prompt = task_context.with_context(task, given)
    if most is not None and len(prompt) > most:
        raise ModelOnexError(
            f"the prompt is {len(prompt)} characters and {TOO_LONG} {most} "
            f"for the 'prompt' field, so it would be refused at submission. "
            f"Shorten the prompt by {len(prompt) - most} characters, or split "
            f"the work across delegations. Read the live limits with "
            f"GET {contracts}.",
            error_code=EnumCoreErrorCode.INVALID_INPUT,
        )
    return prompt
