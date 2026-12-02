# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Plain customer-visible messages (OMN-26620 AC9).

A raw exception, errno, path or environment name never reaches the screen:
it is logged here and a short sentence plus a next step is returned instead.
"""

from __future__ import annotations

import logging
import re
from typing import Any

_LOG = logging.getLogger(__name__)


def _design() -> Any:
    try:
        from .models.model_tui_design import tui_design

        return tui_design()
    except Exception:
        return None


def _str_field(obj: Any, name: str, default: str) -> str:
    if obj is None:
        return default
    value = getattr(obj, name, None)
    if isinstance(value, str) and value:
        return value
    if isinstance(obj, dict):
        value = obj.get(name)
        if isinstance(value, str) and value:
            return value
    return default


def plain_message(
    raw: Any = None,
    next_step: str | None = None,
    what: str | None = None,
    **kwargs: Any,
) -> str:
    """Return a plain sentence plus a next step, logging ``raw`` to the log.

    ``raw`` (an exception, errno, path, or command output) is never placed
    in the returned string; it is written to the log only.
    """
    if next_step is None:
        next_step = kwargs.get("next_step")
    if what is None:
        what = kwargs.get("what", "")
    what = what or ""

    design = _design()
    messages = getattr(design, "messages", None) if design is not None else None
    could_not = _str_field(messages, "could_not", "Could not {what}.")
    default_next = _str_field(messages, "next_step", "Run /doctor.")
    if next_step is None:
        next_step = default_next

    try:
        sentence = (
            could_not.format(what=what)
            if what
            else could_not.replace("{what}", "").strip()
        )
    except (KeyError, ValueError, IndexError):
        sentence = could_not
    sentence = sentence.strip() or "Could not finish that."
    sentence = sentence.rstrip(". ") + "."

    _LOG.warning(
        "raw customer-visible message hidden: %r",
        raw,
        exc_info=isinstance(raw, BaseException),
    )

    return f"{sentence} {next_step}".strip()


#: "onex <group>" as a message names a command to run.
_ONEX_COMMAND = re.compile(r"\bonex ([a-z][a-z0-9-]*)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def names_hidden_command(text: str) -> bool:
    """Whether ``text`` tells someone to run an onex command core hides from
    customers: OMN-26518 answers "No such command" for an internal group unless
    the operator switch is on. A core without that table hides nothing."""
    try:
        from omnibase_core.models.cli.model_cli_command_surface import (
            internal_command_names,
            operator_switch_on,
        )
    except ImportError:
        return False
    if operator_switch_on():
        return False
    hidden = internal_command_names()
    return any(group in hidden for group in _ONEX_COMMAND.findall(text))


def without_hidden_commands(text: str) -> str:
    """``text`` less each sentence that sends a customer to a hidden command
    (decision 1A, 2026-12-02): the TUI offers that step itself."""
    if not names_hidden_command(text):
        return text
    kept = [s for s in _SENTENCE_END.split(text) if not names_hidden_command(s)]
    return " ".join(kept).strip()


# Aliases kept so callers (and tests) can use any of the likely names.
plain_problem = plain_message
plain_customer_message = plain_message
plain_reason_safe = plain_message


class PlainMessage:
    """Object form, for code that prefers a small helper instance."""

    @staticmethod
    def render(
        raw: Any = None, *, next_step: str | None = None, what: str | None = None
    ) -> str:
        return plain_message(raw, next_step=next_step, what=what)


def hide(
    raw: Any = None, *, next_step: str | None = None, what: str | None = None
) -> str:
    return plain_message(raw, next_step=next_step, what=what)
