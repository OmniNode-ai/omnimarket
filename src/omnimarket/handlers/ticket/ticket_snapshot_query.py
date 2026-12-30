# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one Linear query a ticket read sends, its answer and its rate-limit headers (OMN-27938).

One query carries the issue, parent, project, children, attachments, viewer and the first history
page. The POST goes through the infra adapter's ``post_graphql``, which hands back the response, so
the headers that say when the allowance returns are not lost.
"""

from __future__ import annotations

import urllib.error
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.message import Message
from typing import Any, Protocol, cast, runtime_checkable

import httpx
from omnibase_infra.enums import EnumInfraTransportType
from omnibase_infra.errors import (
    InfraAuthenticationError,
    InfraConnectionError,
    InfraRateLimitedError,
    InfraTimeoutError,
)
from omnibase_infra.models.errors import (
    ModelInfraErrorContext,
    ModelTimeoutErrorContext,
)

from omnimarket.models.model_ticket_io import (
    ModelTicketChild,
    ModelTicketStateTransition,
)
from omnimarket.models.model_ticket_snapshot import ModelTicketSnapshot
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError

_HISTORY_PAGE = """
history(first: 100, after: $after) {
  pageInfo { hasNextPage endCursor }
  nodes { createdAt actor { id } fromState { name type } toState { name type } }
}
"""

SNAPSHOT_QUERY = f"""
query GetTicketSnapshot($id: String!, $after: String) {{
  viewer {{ id }}
  issue(id: $id) {{
    id identifier title description url
    state {{ id name type }}
    assignee {{ id name }}
    parent {{ identifier }}
    project {{ id name }}
    children(first: 100) {{ pageInfo {{ hasNextPage }} nodes {{ identifier state {{ type }} }} }}
    attachments(first: 50) {{ pageInfo {{ hasNextPage }} nodes {{ url }} }}
    {_HISTORY_PAGE}
  }}
}}
"""

# The same read with the time of last change, for a Done that is being judged (OMN-28761).
# An ordinary read and the confirmation after a write do not ask for it.
JUDGING_SNAPSHOT_QUERY = SNAPSHOT_QUERY.replace(
    "id identifier title ", "id identifier updatedAt title "
)

HISTORY_PAGE_QUERY = f"""
query GetIssueStateHistory($identifier: String!, $after: String) {{
  issue(id: $identifier) {{ {_HISTORY_PAGE} }}
}}
"""

# A guarded Done asks every answer for the issue id it is about.
GUARDED_HISTORY_QUERY = """
query GetGuardedStateHistory($identifier: String!, $after: String) {
  issue(id: $identifier) {
    id
    history(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id createdAt actor { id } fromState { id } toState { id } }
    }
  }
}
"""

GUARDED_TARGET_QUERY = """
query GetGuardedTargetState($identifier: String!, $name: String!) {
  issue(id: $identifier) {
    id
    team {
      states(filter: { name: { eq: $name } }) {
        pageInfo { hasNextPage }
        nodes { id name type }
      }
    }
  }
}
"""

# The last read before a guarded write: the ticket and the target state in one request.
GUARDED_LAST_QUERY = """
query GetGuardedLastRead($id: String!, $name: String!) {
  viewer { id }
  issue(id: $id) {
    id identifier updatedAt
    state { id name type }
    assignee { id name }
    team {
      states(filter: { name: { eqIgnoreCase: $name } }) {
        pageInfo { hasNextPage }
        nodes { id name type }
      }
    }
  }
}
"""

_SERVICE = "linear"
_OPERATION = "read_ticket"


@runtime_checkable
class ProtocolLinearPoster(Protocol):
    async def post_graphql(
        self, query: str, variables: dict[str, object] | None = None
    ) -> httpx.Response: ...


def retry_at_from_headers(
    headers: Mapping[str, str] | Message, now: datetime
) -> datetime | None:
    """``Retry-After`` (seconds), else ``X-RateLimit-Requests-Reset`` (UTC epoch ms)."""
    try:
        after = headers.get("Retry-After")
        if after:
            found = now + timedelta(seconds=float(after))
        else:
            reset = headers.get("X-RateLimit-Requests-Reset")
            if not reset:
                return None
            found = datetime.fromtimestamp(float(reset) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return found if found > now else None


def retry_at_of(exc: BaseException, now: datetime) -> datetime | None:
    """The time a rate-limit error names, from either transport."""
    if isinstance(exc, TicketRateLimitedError):
        return exc.retry_at
    if isinstance(exc, urllib.error.HTTPError):
        return retry_at_from_headers(exc.headers or {}, now)
    seconds = getattr(exc, "retry_after_seconds", None)
    if seconds is None:
        return None
    return retry_at_from_headers({"Retry-After": str(seconds)}, now)


def is_rate_limit(exc: BaseException) -> bool:
    """A rate-limit answer, from the adapter or from the HTTP gateway's urllib transport."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429
    return isinstance(exc, InfraRateLimitedError)


def _rate_limited_body(body: object) -> bool:
    errors = body.get("errors") if isinstance(body, dict) else None
    return isinstance(errors, list) and any(
        isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "RATELIMITED"
        for e in errors
    )


def _context() -> ModelInfraErrorContext:
    return ModelInfraErrorContext.with_correlation(
        transport_type=EnumInfraTransportType.HTTP,
        operation=_OPERATION,
        target_name=_SERVICE,
    )


async def post_query(
    poster: ProtocolLinearPoster,
    query: str,
    variables: dict[str, object],
    now: datetime,
) -> dict[str, Any]:
    """One POST; the response's ``data``, or the typed error its status names.

    No exception text carries the response: it can hold adapter headers.
    """
    try:
        response = await poster.post_graphql(query, variables)
    except httpx.TimeoutException as exc:
        raise InfraTimeoutError(
            "Linear GraphQL request timed out",
            context=ModelTimeoutErrorContext(
                transport_type=EnumInfraTransportType.HTTP,
                operation=_OPERATION,
                target_name=_SERVICE,
            ),
        ) from exc
    except httpx.HTTPError as exc:
        raise InfraConnectionError(
            "Linear GraphQL transport error", context=_context()
        ) from exc
    status = response.status_code
    try:
        body = response.json()
    except ValueError:
        body = None
    if status == 429 or _rate_limited_body(body):
        raise TicketRateLimitedError(retry_at_from_headers(response.headers, now))
    if status in (401, 403):
        raise InfraAuthenticationError(
            f"Linear API rejected credential (HTTP {status})",
            context=_context(),
            auth_method="api_key",
        )
    if status >= 400 or not isinstance(body, dict) or body.get("errors"):
        raise InfraConnectionError(
            f"Linear GraphQL request refused (HTTP {status})", context=_context()
        )
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def history_page(
    history: object, ticket_id: str, after: str | None
) -> tuple[list[ModelTicketStateTransition], str | None]:
    """One page's transitions and the next cursor.

    Linear's history also records changes that move no state (both states null); those are not
    transitions. Anything that leaves the list possibly incomplete raises.
    """
    if not isinstance(history, dict):
        raise LookupError(f"{ticket_id} has no readable history")
    transitions: list[ModelTicketStateTransition] = []
    for node in history["nodes"]:
        before, moved_to = node["fromState"], node["toState"]
        if before is None and moved_to is None:
            continue
        if before is None or moved_to is None:
            raise LookupError(f"{ticket_id} has a transition with one state")
        transitions.append(
            ModelTicketStateTransition(
                from_state=before["name"],
                from_type=before["type"],
                to_state=moved_to["name"],
                to_type=moved_to["type"],
                at=node["createdAt"],
                actor_id=str((node.get("actor") or {}).get("id") or ""),
            )
        )
    page = history["pageInfo"]
    if not page["hasNextPage"]:
        return transitions, None
    if not page["endCursor"] or page["endCursor"] == after:
        raise RuntimeError(f"{ticket_id} history cursor did not advance")
    return transitions, str(page["endCursor"])


def _whole_page(page: object) -> list[dict[str, Any]] | None:
    """A connection's nodes when all of them are in it, else None."""
    if not isinstance(page, dict) or page["pageInfo"]["hasNextPage"]:
        return None
    return cast("list[dict[str, Any]]", page["nodes"])


def snapshot_from(
    data: Mapping[str, Any], ticket_id: str, read_at: datetime
) -> ModelTicketSnapshot:
    """The snapshot of a ``SNAPSHOT_QUERY`` answer; an unknown ticket raises."""
    issue = data.get("issue")
    if not isinstance(issue, dict) or not issue:
        raise KeyError(f"Issue not found: {ticket_id}")
    state = issue.get("state") or {}
    assignee = issue.get("assignee") or {}
    parent = issue.get("parent") or {}
    project = issue.get("project") or {}
    chain_read = "parent" in issue and "project" in issue
    children = _whole_page(issue.get("children"))
    attachments = _whole_page(issue.get("attachments"))
    related = children is not None and attachments is not None
    history: list[ModelTicketStateTransition] | None = None
    history_next: str | None = None
    history_unread = ""
    try:
        history, history_next = history_page(issue.get("history"), ticket_id, None)
    except Exception as exc:
        history_unread = type(exc).__name__
    return ModelTicketSnapshot(
        ticket_id=str(issue.get("identifier") or ""),
        ticket_url=str(issue.get("url") or ""),
        title=str(issue.get("title") or ""),
        description=str(issue.get("description") or ""),
        ticket_status=str(state.get("name") or state.get("type") or "unknown"),
        assignee=str(assignee.get("name") or assignee.get("id") or ""),
        assignee_id=str(assignee.get("id") or ""),
        chain_read=chain_read,
        chain_unread_reason="" if chain_read else "LookupError",
        parent_id=str(parent.get("identifier") or ""),
        project_id=str(project.get("id") or ""),
        project_name=str(project.get("name") or ""),
        children=[
            ModelTicketChild(
                ticket_id=node["identifier"], state_type=node["state"]["type"]
            )
            for node in children or []
        ]
        if related
        else None,
        attachment_urls=[str(node["url"]) for node in attachments or []]
        if related
        else None,
        history=history,
        history_unread_reason=history_unread,
        history_next=history_next,
        writer_id=str((data.get("viewer") or {}).get("id") or ""),
        read_at=read_at,
        full=True,
    )
