# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the ancestors of named tickets (OMN-26999): the one place the standup milestone reading asks Linear.

``python -m omnimarket.nodes.node_linear_snapshot_effect --ancestry OMN-1,OMN-2`` prints one JSON object, each ticket
mapped to its own identifier followed by its parents', nearest first; a ticket Linear does not know maps to an empty list.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from omnimarket.nodes.node_linear_snapshot_effect.handlers.handler_linear_snapshot import (
    http_post,
)

#: Levels of parents asked for beyond the ticket itself; a chain that reaches this depth is longer than it can report.
ANCESTRY_DEPTH = 12
TICKET_ID_RE = re.compile(r"[A-Z]{2,6}-\d+")
Post = Callable[[str, dict[str, Any]], dict[str, Any]]


def _selection(depth: int) -> str:
    return (
        "identifier"
        if depth == 0
        else f"identifier parent {{ {_selection(depth - 1)} }}"
    )


def ancestry_query(tickets: list[str]) -> str:
    """One query naming each ticket by alias; only ids of the form ABC-123 are put into it."""
    asked = [t for t in tickets if TICKET_ID_RE.fullmatch(t)]
    return (
        "query { "
        + " ".join(
            f'a{i}: issue(id: "{t}") {{ {_selection(ANCESTRY_DEPTH)} }}'
            for i, t in enumerate(asked)
        )
        + " }"
    )


def read_ancestry(tickets: list[str], post: Post = http_post) -> dict[str, list[str]]:
    """Each ticket's chain of identifiers, itself first. Tickets that are not ids are left out of the answer."""
    asked = [t for t in tickets if TICKET_ID_RE.fullmatch(t)]
    if not asked:
        return {}
    data = post(ancestry_query(asked), {})
    out: dict[str, list[str]] = {}
    for index, ticket in enumerate(asked):
        node: Any = data.get(f"a{index}")
        chain: list[str] = []
        while isinstance(node, dict) and node.get("identifier"):
            chain.append(str(node["identifier"]))
            node = node.get("parent")
        out[ticket] = chain
    return out
