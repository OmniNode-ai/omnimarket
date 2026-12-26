# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the engine's own tool calls hold a delegate call (OMN-27914).

A lane that declares ``delegated=0`` with ``not-attempted:<status>`` only repeats its own outcome in that reason; nothing
compared it with the brief or with the engine's calls. The close node counts the delegate calls in the engine events and
marks a finishing outcome of a lane whose brief carries a delegation step ``partial`` when the count is zero.

A delegate call is a Bash (claude) or command_execution (codex) call whose command runs ``onex delegate``, the harness
delegate script or the receipted step script. The count is a reading of the events, not a check that the call answered.
"""

from __future__ import annotations

import re
from typing import Any

from .exemplar_graph_cell import carries_step, task_prose

NOT_OBSERVED_PROBLEM = "no delegate call in the engine output"
STEP_NAMES = ("Delegation step", "Delegation")
NOT_ATTEMPTED_PREFIX = "not-attempted:"
DELEGATE_COMMAND_RE = re.compile(
    r"\bonex(?:-|\s+)delegate\b|\bscripts/onex[\"']?\s+delegate\b"
    r"|\bharness_delegate\.py\b|\bdelegation_step\.py\b|\blanding_text\.py\b"
)


def brief_has_delegation_step(brief: str) -> bool:
    """True when the brief's own prose carries a ``Delegation step:`` line or a ``## Delegation`` section."""
    prose = task_prose(brief or "")
    return any(carries_step(prose, name) for name in STEP_NAMES)


def _commands(event: dict[str, Any]) -> list[tuple[str, str]]:
    """The (call id, command) pairs of one event; a call's input fingerprint carries no command."""
    found: list[tuple[str, str]] = []
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if event.get("type") == "assistant" and isinstance(content, list):
        for block in content:
            if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                continue
            args = block.get("input")
            command = args.get("command") if isinstance(args, dict) else None
            if block.get("name") == "Bash" and isinstance(command, str):
                found.append((str(block.get("id")), command))
    item = event.get("item")
    if isinstance(item, dict) and item.get("type") == "command_execution":
        command = item.get("command")
        if isinstance(command, str):
            found.append((str(item.get("id")), command))
    return found


def delegate_calls(events: tuple[dict[str, Any], ...] | None) -> int | None:
    """The delegate calls in the engine events, each call counted once; None when no events were supplied."""
    if not events:
        return None
    seen: set[str] = set()
    for event in events:
        for call_id, command in _commands(event):
            if DELEGATE_COMMAND_RE.search(command):
                seen.add(call_id)
    return len(seen)


def declared_not_attempted(delegation: dict[str, str]) -> bool:
    """True when the DELEGATION line declares ``delegated=0`` with a ``not-attempted:<status>`` reason."""
    return delegation.get("delegated") == "0" and delegation.get(
        "reason", ""
    ).startswith(NOT_ATTEMPTED_PREFIX)
