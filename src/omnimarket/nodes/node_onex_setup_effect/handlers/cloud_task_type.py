# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The task type a cloud run uses when the person names none (OMN-27629 AC42).

onex cloud delegate and the onex TUI's Cloud mode pick it from the prompt, the
same way local work does, and say which they picked.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import click

from omnimarket.inference.task_class_authority import (
    EnumTaskTypeResolution,
    TaskClassSelectionError,
    load_task_class_authority,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import _fail

TASK_TYPE_HELP: Final = (
    "Choose a task type. If you leave it out, onex picks one from your prompt."
)
TASK_TYPE_LINES: Final = {
    "picked": "Task type: {task_type}, picked from your prompt",
    "fallback": "Task type: {task_type}, used as a fallback",
}
TASK_TYPE_UNAVAILABLE: Final = (
    "onex could not pick a task type. Choose one with --task-type."
)


def pick(
    prompt: str, choice: str | None, public_task_classes: Callable[[], frozenset[str]]
) -> tuple[str, str]:
    """The task type a cloud run is sent with, and how it was decided.

    A validated choice is kept. Otherwise onex picks one from the prompt the way
    local work does, only from the task types the cloud accepts, and falls back
    to the declared fallback when the pick is not one of them.
    """
    if choice is not None:
        return choice, "chosen"

    try:
        authority = load_task_class_authority()
        public = public_task_classes()
    except (ImportError, OSError, ValueError) as exc:
        raise _fail(TASK_TYPE_UNAVAILABLE) from exc

    try:
        pick = authority.resolve_task_type(prompt, explicit=None)
    except TaskClassSelectionError:
        # A withheld class can claim a prompt but cannot be sent to the cloud.
        pick = None
    if pick is not None and pick.task_type in public:
        if pick.resolution is EnumTaskTypeResolution.FALLBACK:
            return _said(pick.task_type, "fallback")
        return _said(pick.task_type, "picked")

    fallback = authority.selection_fallback
    if (
        fallback is None
        or fallback.task_class not in public
        or authority.unroutable_refusal(fallback.task_class)
    ):
        raise _fail(TASK_TYPE_UNAVAILABLE)
    return _said(fallback.task_class, "fallback")


def _said(task_type: str, resolution: str) -> tuple[str, str]:
    """Tell the person, on stderr, which task type onex used and why."""
    click.echo(TASK_TYPE_LINES[resolution].format(task_type=task_type), err=True)
    return task_type, resolution
