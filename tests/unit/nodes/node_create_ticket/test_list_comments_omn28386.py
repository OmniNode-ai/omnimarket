# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticketing node lists the comments created after an instant (OMN-28386)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    LinearTicketHttpGateway,
)

SINCE = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)


class _Gateway(LinearTicketHttpGateway):
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        super().__init__("unused-test-key")
        self.pages = pages
        self.calls: list[dict[str, object]] = []

    def _post(self, query: str, variables: dict[str, object]) -> Any:
        self.calls.append(variables)
        return self.pages[min(len(self.calls), len(self.pages)) - 1]


def _page(*bodies: str, more: bool = False) -> dict[str, Any]:
    nodes = [
        {
            "id": f"c{i}",
            "body": body,
            "createdAt": "2026-12-25T11:00:00.000Z",
            "issue": {"identifier": "OMN-1"},
        }
        for i, body in enumerate(bodies)
    ]
    return {
        "data": {
            "comments": {
                "pageInfo": {"hasNextPage": more, "endCursor": "next"},
                "nodes": nodes,
            }
        }
    }


def _list(gateway: _Gateway) -> Any:
    return HandlerCreateTicket(linear_client=gateway).handle(
        ModelCreateTicketRequest(
            operation=EnumTicketOperation.LIST_COMMENTS, since=SINCE
        )
    )


def test_lists_every_page_with_first_lines_only() -> None:
    gateway = _Gateway([_page("actor: a (b)\nrest", more=True), _page("hello")])
    result = _list(gateway)
    assert [c.first_line for c in result.comments] == ["actor: a (b)", "hello"]
    assert result.comments_complete is True
    assert gateway.calls[0] == {"since": "2026-12-25T10:00:00+00:00", "after": None}
    assert gateway.calls[1]["after"] == "next"


def test_an_empty_window_is_an_empty_list() -> None:
    result = _list(_Gateway([_page()]))
    assert result.comments == []
    assert result.comments_complete is True


def test_a_window_past_the_page_limit_is_incomplete() -> None:
    result = _list(_Gateway([_page("x", more=True)]))
    assert result.comments_complete is False


def test_a_missing_connection_is_not_an_empty_window() -> None:
    with pytest.raises(KeyError):
        _list(_Gateway([{"data": {}}]))


def test_since_is_required_and_belongs_to_list_comments_only() -> None:
    with pytest.raises(ValueError, match="requires since"):
        ModelCreateTicketRequest(operation=EnumTicketOperation.LIST_COMMENTS)
    with pytest.raises(ValueError, match="only valid with operation=list_comments"):
        ModelCreateTicketRequest(
            operation=EnumTicketOperation.READ, ticket_id="OMN-1", since=SINCE
        )
