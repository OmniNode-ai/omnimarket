# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket a pull request declares, shared by the goal-scope rule and its callers (OMN-28008)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

GOAL_TICKET = re.compile(r"\bOMN-\d+\b")
GOAL_BODY_TICKET = re.compile(r"^[ \t]*Ticket:[ \t]*(OMN-\d+)\b", re.MULTILINE)


def declared_ticket(facts: Mapping[str, Any]) -> str:
    """The ticket a pull request declares: the first ticket its title names (the ``type(OMN-n): ...`` form every lane uses), else the
    first ``Ticket: OMN-n`` line of its body, else ''. One ticket per pull request: a body that also names an umbrella does not
    make the pull request a member of it."""
    if match := GOAL_TICKET.search(str(facts.get("title") or "")):
        return match.group(0)
    match = GOAL_BODY_TICKET.search(str(facts.get("body") or ""))
    return match.group(1) if match else ""
