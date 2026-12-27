# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's read answers a ticket's state history (OMN-28010).

A reopen has no source without it: the ticket's current state says nothing of a move out of
Done. A history that could not be read is marked unread and is never an empty list, which
would say the ticket never changed state.

The gateway is real; only its one transport call is answered, from a recorded Linear response
(``fixtures/linear_issue_history_reopened.json``: state names, state types and instants only).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    LinearTicketHttpGateway,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

_FIXTURE = Path(__file__).parent / "fixtures" / "linear_issue_history_reopened.json"


class _Tracker:
    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id,
            title="T",
            description="",
            state="In Progress",
            assignee="",
            url="https://linear.app/x",
        )

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds


class _Gateway(LinearTicketHttpGateway):
    """Answers each history query with the next recorded page; an exception page is raised."""

    def __init__(self, pages: list[object]) -> None:
        super().__init__("not-a-real-key")
        self.pages = list(pages)
        self.sent: list[dict[str, object]] = []

    def _post(self, query: str, variables: dict[str, object]) -> Any:
        if "history" not in query:
            return {"data": {"issue": {"parent": None, "project": None}}}
        self.sent.append(variables)
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page


class _Handler(HandlerCreateTicket):
    def __init__(self, gateway: _Gateway) -> None:
        super().__init__(linear_client=gateway)

    def _get_tracker(self) -> _Tracker:
        return _Tracker()


def _node(at: str, from_state: str | None, to_state: str | None) -> dict[str, object]:
    def state(name: str | None) -> dict[str, str] | None:
        return None if name is None else {"name": name, "type": "started"}

    return {"createdAt": at, "fromState": state(from_state), "toState": state(to_state)}


def _page(
    nodes: list[dict[str, object]], *, more: bool = False, cursor: str = "c-1"
) -> dict[str, object]:
    return {
        "data": {
            "issue": {
                "history": {
                    "pageInfo": {"hasNextPage": more, "endCursor": cursor},
                    "nodes": nodes,
                }
            }
        }
    }


async def _read(gateway: _Gateway) -> dict[str, Any]:
    """One read through the write effect, as the bus consumer publishes its terminal."""
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _Handler(gateway)
    )
    terminal = await effect.handle(
        ModelTicketWriteRequest.model_validate(
            {
                "operation": "read",
                "ticket_id": "OMN-2",
                "correlation_id": uuid4(),
                "idempotency_key": "k",
                "requested_by_lane": "lane",
            }
        )
    )
    assert isinstance(terminal, ModelTicketWriteCompleted)
    return dict(json.loads(terminal.model_dump_json())["result"])


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


async def test_state_history_is_oldest_first_across_pages() -> None:
    gateway = _Gateway(
        [
            _page(
                [
                    _node("2026-01-03T00:00:00.000Z", "In Progress", "Done"),
                    _node("2026-01-02T00:00:00.000Z", None, None),
                ],
                more=True,
            ),
            _page([_node("2026-01-01T00:00:00.000Z", "Backlog", "In Progress")]),
        ]
    )
    result = await _read(gateway)
    assert result["state_history_read"] is True
    assert [
        (t["from_state"], t["to_state"], _instant(t["at"]))
        for t in result["state_history"]
    ] == [
        ("Backlog", "In Progress", _instant("2026-01-01T00:00:00+00:00")),
        ("In Progress", "Done", _instant("2026-01-03T00:00:00+00:00")),
    ]
    assert [v["after"] for v in gateway.sent] == [None, "c-1"]


async def test_history_unread_never_changed_is_an_empty_list_marked_read() -> None:
    result = await _read(
        _Gateway([_page([_node("2026-01-01T00:00:00.000Z", None, None)])])
    )
    assert result["state_history_read"] is True
    assert result["state_history"] == []
    assert result["state_history_unread_reason"] == ""


@pytest.mark.parametrize(
    ("pages", "reason"),
    [
        ([ConnectionError("secret-header-value")], "ConnectionError"),
        ([{"data": {"issue": None}}], "LookupError"),
        ([{"data": {"issue": {"history": None}}}], "LookupError"),
        ([_page([], more=True), TimeoutError()], "TimeoutError"),
        ([_page([], more=True), _page([], more=True)], "RuntimeError"),
        ([_page([_node("2026-01-01T00:00:00.000Z", None, "Done")])], "LookupError"),
    ],
    ids=[
        "transport",
        "unknown-ticket",
        "no-history",
        "second-page",
        "cursor-stuck",
        "half-a-transition",
    ],
)
async def test_history_unread_is_marked_and_never_an_empty_list(
    pages: list[object], reason: str
) -> None:
    result = await _read(_Gateway(pages))
    assert result["status"] == "read"
    assert result["state_history_read"] is False
    assert result["state_history"] is None
    assert result["state_history_unread_reason"] == reason
    assert "secret" not in json.dumps(result)


async def test_recorded_reopen_returns_the_move_out_of_done_with_its_instant() -> None:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    result = await _read(_Gateway([recorded]))
    history = result["state_history"]
    reopens = [
        t
        for t in history
        if t["from_type"] == "completed" and t["to_state"] == "In Progress"
    ]
    assert [(t["from_state"], _instant(t["at"])) for t in reopens] == [
        ("Done", _instant("2026-12-05T10:30:13.210+00:00"))
    ]
    assert [t["to_state"] for t in history] == ["In Progress", "Done", "In Progress"]
