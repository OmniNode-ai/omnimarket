# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The proven end of a paged connection and the verdict on one ticket (OMN-28623).

No I/O: the caller hands in each page. ``read_to_end`` is the one reader of the paging facts, used
for children, attachments and a team's states.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class TicketHeader:
    """The fields every page of one ticket repeats."""

    issue_id: str
    identifier: str
    updated_at: str
    team_id: str
    team_key: str
    state_id: str
    state_name: str
    state_type: str


def _text(source: object, key: str) -> str | None:
    value = source.get(key) if isinstance(source, dict) else None
    return value if isinstance(value, str) and value else None


def header_of(issue: object) -> TicketHeader | None:
    """The header of one answered issue, or None when any field is absent."""
    if not isinstance(issue, dict):
        return None
    team, state = issue.get("team"), issue.get("state")
    issue_id = _text(issue, "id")
    identifier = _text(issue, "identifier")
    updated_at = _text(issue, "updatedAt")
    team_id, team_key = _text(team, "id"), _text(team, "key")
    state_id = _text(state, "id")
    state_name, state_type = _text(state, "name"), _text(state, "type")
    if (
        issue_id is None
        or identifier is None
        or updated_at is None
        or team_id is None
        or team_key is None
        or state_id is None
        or state_name is None
        or state_type is None
    ):
        return None
    return TicketHeader(
        issue_id=issue_id,
        identifier=identifier,
        updated_at=updated_at,
        team_id=team_id,
        team_key=team_key,
        state_id=state_id,
        state_name=state_name,
        state_type=state_type,
    )


async def read_to_end(
    first_page: object,
    next_page: Callable[[str], Awaitable[object]],
    max_pages: int,
) -> tuple[list[dict[str, object]] | None, str]:
    """``(nodes, "")`` when the connection's end is proven, else ``(None, reason)``.

    Each page needs an explicit list, node ids not seen before, a true or false for the next page
    and, when it says there is one or carries nodes, a cursor not seen before.
    """
    nodes: list[dict[str, object]] = []
    ids: set[str] = set()
    cursors: set[str] = set()
    page = first_page
    for number in range(1, max_pages + 1):
        if not isinstance(page, dict):
            return None, "page_missing"
        found = page.get("nodes")
        if not isinstance(found, list):
            return None, "list_missing"
        for node in found:
            node_id = _text(node, "id")
            if node_id is None:
                return None, "node_id_missing"
            if node_id in ids:
                return None, "id_repeated"
            ids.add(node_id)
            nodes.append(node)
        info = page.get("pageInfo")
        more = info.get("hasNextPage") if isinstance(info, dict) else None
        if not isinstance(info, dict) or not isinstance(more, bool):
            return None, "next_page_flag_missing"
        cursor = info.get("endCursor")
        if more or found or cursor is not None:
            if not isinstance(cursor, str) or not cursor:
                return None, "cursor_missing"
            if cursor in cursors:
                return None, "cursor_repeated"
            cursors.add(cursor)
        if not more:
            return nodes, ""
        if number < max_pages:
            page = await next_page(str(cursor))
    return None, "page_limit"


def ticket_read_verdict(
    *,
    asked: str,
    stop_reason: str,
    headers: Sequence[TicketHeader | None],
    children_reason: str,
    attachments_reason: str,
    states_reason: str,
    team_states: Sequence[tuple[str, str, str]],
) -> str:
    """Return "" for a complete read, else the first failure reason."""
    if stop_reason:
        return stop_reason
    if not headers:
        return "issue_missing"
    seen = [header for header in headers if header is not None]
    if len(seen) != len(headers):
        return "header_incomplete"
    first = seen[0]
    if first.identifier != asked:
        return "number_differs"
    if first.team_key != asked.rsplit("-", 1)[0]:
        return "team_differs"
    if any(header.issue_id != first.issue_id for header in seen):
        return "id_moved"
    if any(header.updated_at != first.updated_at for header in seen):
        return "revision_moved"
    if any(
        (header.state_id, header.state_name, header.state_type)
        != (first.state_id, first.state_name, first.state_type)
        for header in seen
    ):
        return "state_moved"
    if children_reason:
        return "children_" + children_reason
    if attachments_reason:
        return "attachments_" + attachments_reason
    if states_reason:
        return "team_states_" + states_reason
    for state_id, name, state_type in team_states:
        if state_id == first.state_id:
            if name != first.state_name or state_type != first.state_type:
                return "state_differs"
            return ""
    return "state_unknown"


__all__ = ["TicketHeader", "header_of", "read_to_end", "ticket_read_verdict"]
