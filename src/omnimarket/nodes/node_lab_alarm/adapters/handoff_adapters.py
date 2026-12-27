# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two readers of the handoff-refusal-unanswered condition (OMN-23242).

Ledger rows come from the work-ledger query node over the bus, never from a ledger file; a repository's open pull
requests come from the GitHub gateway node.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import datetime

from pydantic import BaseModel, ValidationError

from omnimarket.handlers.scm.handler_gateway_read_client import (
    GatewayReadError,
    _token_resolves,
    read_in_process,
    read_over_bus,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelOpenPrsResult,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusQueryCaller,
    ProtocolGatewayReader,
    _result_body,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelHandoffRefusalUnansweredSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    HandoffRowsUnreadableError,
    OpenPrsUnreadableError,
    ProjectionUnreadableError,
)

_ROW_TYPES = ("MSG", "ACK", "CLAIM")


class BusHandoffRows(BusQueryCaller):
    """Every MSG, ACK and CLAIM row since ``since``, page by page; a partial read is unread."""

    def __init__(
        self,
        lane: str,
        settings: ModelHandoffRefusalUnansweredSettings,
        *,
        call: Callable[[BaseModel, uuid.UUID], ModelScmTerminal] | None = None,
    ) -> None:
        super().__init__(lane, settings.timeout_seconds, call=call)
        self._page_size = settings.page_size
        self._max_pages = settings.max_pages

    def read(self, since: datetime) -> tuple[str, ...]:
        lines: list[str] = []
        cursor: str | None = None
        for _ in range(self._max_pages):
            result = self._page(since, cursor)
            lines.extend(row.text for row in result.rows)
            cursor = result.next_cursor
            if cursor is None:
                if result.truncated:
                    raise HandoffRowsUnreadableError("the query node cut the answer")
                return tuple(lines)
        raise HandoffRowsUnreadableError(
            f"more rows remain after {self._max_pages} pages"
        )

    def _page(self, since: datetime, cursor: str | None) -> ModelWorkLedgerQueryResult:
        correlation_id = uuid.uuid4()
        request = ModelWorkLedgerQueryRequest(
            correlation_id=correlation_id,
            query=EnumWorkLedgerQueryKind.ROWS,
            since=since,
            kinds=_ROW_TYPES,
            page_size=self._page_size,
            cursor=cursor,
        )
        try:
            terminal = self._call(request, correlation_id)
            if terminal.failed or terminal.payload.get("status") == "failed":
                raise HandoffRowsUnreadableError(
                    f"the query node refused: {terminal.payload.get('error', 'no reason given')}"
                )
            result = ModelWorkLedgerQueryResult.model_validate(
                _result_body(terminal.payload)
            )
        except (ProjectionUnreadableError, ValidationError) as exc:
            raise HandoffRowsUnreadableError(str(exc)[:300]) from exc
        if result.error or result.refusal is not None or result.status != "ok":
            raise HandoffRowsUnreadableError(
                f"the query node answered {result.status}: {result.error or result.refusal}"
            )
        return result


def route_gateway_read(
    timeout_seconds: float, request: ModelGithubGatewayRequest
) -> GithubGatewayResult:
    """In process where the gateway's own token resolves, else the deployed gateway over the bus."""
    if _token_resolves():
        return read_in_process(request)
    return read_over_bus(request, timeout_s=timeout_seconds)


class GatewayOpenPrs:
    """A repository's open pull request numbers; a list cut at the limit is unread, so nothing reads as closed."""

    def __init__(
        self,
        settings: ModelHandoffRefusalUnansweredSettings,
        client: ProtocolGatewayReader,
    ) -> None:
        self._settings = settings
        self._client = client

    def open_numbers(self, repository: str) -> frozenset[int]:
        request = ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.OPEN_PRS_LIST,
            repo=repository,
            limit=self._settings.open_prs_limit,
        )
        try:
            result = self._client.read(request)
        except GatewayReadError as exc:
            raise OpenPrsUnreadableError(str(exc)) from exc
        if not isinstance(result, ModelOpenPrsResult):
            raise OpenPrsUnreadableError(
                f"the gateway answered {type(result).__name__}, not open pull requests"
            )
        if result.count >= self._settings.open_prs_limit:
            raise OpenPrsUnreadableError("the open list reached its limit")
        return frozenset(pr.number for pr in result.prs)


class InMemoryHandoffRows:
    def __init__(
        self, rows: tuple[str, ...] = (), unreadable: str | None = None
    ) -> None:
        self._rows = rows
        self._unreadable = unreadable

    def read(self, since: datetime) -> tuple[str, ...]:
        if self._unreadable:
            raise HandoffRowsUnreadableError(self._unreadable)
        return self._rows


class InMemoryOpenPrs:
    def __init__(
        self,
        open: Mapping[str, set[int]] | None = None,
        unreadable: str | None = None,
    ) -> None:
        self._open = dict(open or {})
        self._unreadable = unreadable

    def open_numbers(self, repository: str) -> frozenset[int]:
        if self._unreadable:
            raise OpenPrsUnreadableError(self._unreadable)
        return frozenset(self._open.get(repository, set()))


__all__ = [
    "BusHandoffRows",
    "GatewayOpenPrs",
    "InMemoryHandoffRows",
    "InMemoryOpenPrs",
]
