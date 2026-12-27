# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""read_batch with ``complete``: each ticket's state and whole children, or undecided (OMN-28623).

Queries only. The read is its own generation: it takes no kept copy and begins no shared flight.
The node's rate-limit block holds it, and its own rate-limit answer sets that block.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from typing import Any

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.ticket.ticket_snapshot_query import (
    ATTACHMENTS_PAGE_QUERY,
    CHILDREN_PAGE_QUERY,
    COMPLETE_TICKET_QUERY,
    TEAM_STATES_QUERY,
    ProtocolLinearPoster,
    post_query,
)
from omnimarket.handlers.ticket_read_batch_bound import NODE_NAME
from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
    ModelTeamState,
    ModelTeamStatesExport,
    ModelTicketBatchEntry,
    ModelTicketChild,
    ModelTicketStateRead,
)
from omnimarket.models.overlay_documents.model_ticket_read_batch_overlay import (
    ModelTicketReadBatchOverlay,
)
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError
from omnimarket.nodes.node_create_ticket.handlers.core_ticket_complete import (
    TicketHeader,
    header_of,
    read_to_end,
    ticket_read_verdict,
)

_RATE_LIMITED = "rate_limited"
_LIMIT_KEYS = ("complete_read_max_pages", "complete_read_timeout_s")


class _Run:
    """One request: its transport, limits and the first rate-limit answer."""

    def __init__(
        self,
        poster: ProtocolLinearPoster,
        copies: TicketReadCopies,
        max_pages: int,
        timeout_s: float,
    ) -> None:
        self.poster = poster
        self.copies = copies
        self.max_pages = max_pages
        self.timeout_s = timeout_s
        self.limited = False
        self.retry_at: datetime | None = None

    async def post(self, query: str, variables: dict[str, object]) -> dict[str, Any]:
        blocked = self.copies.blocked_until()
        if self.limited or blocked is not None:
            raise TicketRateLimitedError(blocked or self.retry_at)
        try:
            return await post_query(self.poster, query, variables, self.copies.now())
        except TicketRateLimitedError as exc:
            self.limited = True
            self.retry_at = exc.retry_at
            if exc.retry_at is not None:
                self.copies.block_until(exc.retry_at)
            raise


def _failure(exc: Exception) -> str:
    """The reason a transport failure leaves; the type name alone, never its text."""
    if isinstance(exc, TicketRateLimitedError):
        return _RATE_LIMITED
    if isinstance(exc, TimeoutError):
        return "time_limit"
    return f"read_error:{type(exc).__name__}"


def _children(nodes: list[dict[str, object]]) -> list[ModelTicketChild] | None:
    """The children as answered, or None when one lacks its number or state type."""
    children: list[ModelTicketChild] = []
    for node in nodes:
        identifier, state = node.get("identifier"), node.get("state")
        state_type = state.get("type") if isinstance(state, dict) else None
        if not isinstance(identifier, str) or not identifier:
            return None
        if not isinstance(state_type, str) or not state_type:
            return None
        children.append(ModelTicketChild(ticket_id=identifier, state_type=state_type))
    return children


class _TicketPages:
    """The headers and both connections of one ticket, as far as they were read."""

    def __init__(self, run: _Run, ticket_id: str) -> None:
        self.run = run
        self.ticket_id = ticket_id
        self.headers: list[TicketHeader | None] = []
        self.children: list[ModelTicketChild] | None = None
        self.attachments: list[str] | None = None
        self.children_reason = ""
        self.attachments_reason = ""
        self.stop_reason = ""

    async def _issue(self, query: str, after: str | None) -> dict[str, Any]:
        data = await self.run.post(query, {"id": self.ticket_id, "after": after})
        issue = data.get("issue")
        self.headers.append(header_of(issue))
        return issue if isinstance(issue, dict) else {}

    async def read(self) -> None:
        first = await self._issue(COMPLETE_TICKET_QUERY, None)
        if not first:
            return

        async def _more_children(after: str) -> object:
            return (await self._issue(CHILDREN_PAGE_QUERY, after)).get("children")

        async def _more_attachments(after: str) -> object:
            page = await self._issue(ATTACHMENTS_PAGE_QUERY, after)
            return page.get("attachments")

        nodes, self.children_reason = await read_to_end(
            first.get("children"), _more_children, self.run.max_pages
        )
        if nodes is not None:
            self.children = _children(nodes)
            if self.children is None:
                self.children_reason = "node_incomplete"
        nodes, self.attachments_reason = await read_to_end(
            first.get("attachments"), _more_attachments, self.run.max_pages
        )
        if nodes is not None:
            urls = [node.get("url") for node in nodes]
            if all(isinstance(url, str) and url for url in urls):
                self.attachments = [str(url) for url in urls]
            else:
                self.attachments_reason = "node_incomplete"

    async def read_bounded(self) -> None:
        try:
            await asyncio.wait_for(self.read(), timeout=self.run.timeout_s)
        except Exception as exc:
            self.stop_reason = _failure(exc)

    @property
    def team(self) -> tuple[str, str] | None:
        first = self.headers[0] if self.headers else None
        return None if first is None else (first.team_id, first.team_key)


def _digest(team_id: str, states: list[ModelTeamState]) -> str:
    rows = sorted([s.state_id, s.name, s.type] for s in states)
    text = json.dumps([team_id, rows], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _team_states(run: _Run, team_id: str, team_key: str) -> ModelTeamStatesExport:
    """The team's states to a proven end, with time and digest, or the reason they are unknown."""
    read_at = run.copies.now()

    async def _page(after: str | None) -> object:
        data = await run.post(TEAM_STATES_QUERY, {"id": team_id, "after": after})
        team = data.get("team")
        if not isinstance(team, dict) or team.get("id") != team_id:
            return None
        return team.get("states")

    async def _all() -> tuple[list[dict[str, object]] | None, str]:
        return await read_to_end(await _page(None), _page, run.max_pages)

    try:
        nodes, reason = await asyncio.wait_for(_all(), timeout=run.timeout_s)
    except Exception as exc:
        nodes, reason = None, _failure(exc)
    states: list[ModelTeamState] | None = None
    if nodes is not None:
        try:
            states = [
                ModelTeamState.model_validate(
                    {
                        "state_id": node["id"],
                        "name": node["name"],
                        "type": node["type"],
                    }
                )
                for node in nodes
            ]
        except (KeyError, ValueError):
            reason = "node_incomplete"
    return ModelTeamStatesExport(
        team_id=team_id,
        team_key=team_key,
        read_at=read_at,
        states=states,
        digest=None if states is None else _digest(team_id, states),
        undecided_reason=reason,
    )


def _state_read(
    pages: _TicketPages,
    export: ModelTeamStatesExport | None,
    read_at: datetime,
) -> ModelTicketStateRead:
    states = export.states if export is not None else None
    reason = ticket_read_verdict(
        asked=pages.ticket_id,
        stop_reason=pages.stop_reason,
        headers=pages.headers,
        children_reason=pages.children_reason,
        attachments_reason=pages.attachments_reason,
        states_reason=export.undecided_reason if export is not None else "",
        team_states=[(s.state_id, s.name, s.type) for s in states or []],
    )
    header = pages.headers[0] if pages.headers else None
    if reason or header is None:
        return ModelTicketStateRead(
            ticket_id=pages.ticket_id,
            decided=False,
            undecided_reason=reason or "issue_missing",
            read_at=read_at,
        )
    return ModelTicketStateRead(
        ticket_id=pages.ticket_id,
        decided=True,
        issue_id=header.issue_id,
        team_id=header.team_id,
        team_key=header.team_key,
        updated_at=header.updated_at,
        state_id=header.state_id,
        state_name=header.state_name,
        state_type=header.state_type,
        children=pages.children,
        attachment_urls=pages.attachments,
        read_at=read_at,
    )


def complete_read_limits() -> tuple[int, int] | str:
    """``(max pages, seconds)`` from the settings store, or why the read is refused."""
    overlay = load_store_setting(
        NODE_NAME,
        ModelTicketReadBatchOverlay,
        process_environment(),
        default=ModelTicketReadBatchOverlay(),
    )
    pages = overlay.complete_read_max_pages
    seconds = overlay.complete_read_timeout_s
    if pages is None or seconds is None:
        unset = [k for k in _LIMIT_KEYS if getattr(overlay, k) is None]
        return f"complete read refused: {NODE_NAME} setting not set: {', '.join(unset)}"
    return pages, seconds


async def complete_read(
    request: ModelCreateTicketRequest,
    poster: object,
    *,
    copies: TicketReadCopies,
    limits: tuple[int, int],
    concurrency: int,
) -> ModelCreateTicketResult:
    """One entry per number asked, in the order asked, and each named team's states."""
    read_at = copies.now()
    tickets: list[_TicketPages] = []
    exports: dict[tuple[str, str], ModelTeamStatesExport] = {}
    if isinstance(poster, ProtocolLinearPoster):
        run = _Run(poster, copies, *limits)
        tickets = [_TicketPages(run, t) for t in request.ticket_ids]
        slots = asyncio.Semaphore(concurrency)

        async def _bounded(pages: _TicketPages) -> None:
            async with slots:
                await pages.read_bounded()

        await asyncio.gather(*(_bounded(pages) for pages in tickets))
        for pages in tickets:
            if pages.team is not None and pages.team not in exports:
                exports[pages.team] = await _team_states(run, *pages.team)
        retry_at = copies.blocked_until() or run.retry_at
    else:
        retry_at = None
        run = _Run(_NoPoster(), copies, *limits)
        for ticket_id in request.ticket_ids:
            tickets.append(_TicketPages(run, ticket_id))
            tickets[-1].stop_reason = "no_graphql_transport"
    batch: list[ModelTicketBatchEntry] = []
    for pages in tickets:
        found = _state_read(
            pages, exports.get(pages.team) if pages.team else None, read_at
        )
        batch.append(
            ModelTicketBatchEntry(
                ticket_id=pages.ticket_id,
                read=found.decided,
                ticket_status=found.state_name or "",
                unread_reason=found.undecided_reason,
                retry_at=retry_at
                if found.undecided_reason.endswith(_RATE_LIMITED)
                else None,
                state_read=found,
            )
        )
    return ModelCreateTicketResult(
        status="read_batch",
        operation=EnumTicketOperation.READ_BATCH,
        team=request.team,
        batch=batch,
        team_states=list(exports.values()),
    )


class _NoPoster:
    """Stands where no GraphQL transport was given; nothing is sent."""

    async def post_graphql(
        self, query: str, variables: dict[str, object] | None = None
    ) -> Any:
        raise ConnectionError("no GraphQL transport")


__all__ = ["complete_read", "complete_read_limits"]
