# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's read and read_batch answer a ticket's parent and project (OMN-28009).

The landing controller runs on a host that holds no Linear key (a key never sits on a lab host),
so it reads a ticket's chain through this node over the bus. The answer must say which tickets'
chains were read: an empty parent on a chain that was never read is not "no parent".
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    LinearTicketHttpGateway,
    ModelCreateTicketRequest,
)
from tests.nodes.node_create_ticket.test_compact_result import _Client, _Tracker

pytestmark = pytest.mark.unit


class _ChainReader:
    """Answers a recorded parent and project per ticket; a ticket named in ``broken`` raises."""

    def __init__(self, broken: set[str] | None = None) -> None:
        self.broken = broken or set()
        self.asked: list[str] = []
        self.facts = {
            "OMN-2": ("OMN-1", "proj-1", "Goal project"),
            "OMN-3": ("", "", ""),
        }

    def read_chain(self, ticket_id: str) -> tuple[str, str, str]:
        self.asked.append(ticket_id)
        if ticket_id in self.broken:
            raise ConnectionError("secret-header-value")
        return self.facts.get(ticket_id, ("OMN-9", "", ""))


class _Handler(HandlerCreateTicket):
    def __init__(self, state: _Tracker, chain: _ChainReader) -> None:
        super().__init__()
        self._state = state
        self._chain = chain

    def _get_tracker(self) -> _Client:
        return _Client(self._state)

    def _get_chain_reader(self) -> _ChainReader:
        return self._chain


def _batch(ids: list[str]) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ids}
    )


def test_read_batch_answers_parent_and_project_and_says_the_chain_was_read() -> None:
    chain = _ChainReader()
    result = _Handler(_Tracker(), chain).handle(_batch(["OMN-2", "OMN-3"]))
    two, three = result.batch
    assert (two.read, two.chain_read) == (True, True)
    assert (two.parent_id, two.project_id, two.project_name) == (
        "OMN-1",
        "proj-1",
        "Goal project",
    )
    # A ticket with no parent and no project: read, and said to have none.
    assert (three.chain_read, three.parent_id, three.project_id) == (True, "", "")
    assert sorted(chain.asked) == ["OMN-2", "OMN-3"]


def test_read_batch_marks_an_unread_chain_unread_never_empty() -> None:
    chain = _ChainReader(broken={"OMN-2"})
    result = _Handler(_Tracker(), chain).handle(_batch(["OMN-2", "OMN-3"]))
    two, three = result.batch
    assert two.read is True  # status, assignee and title were read
    assert two.chain_read is False
    assert two.chain_unread_reason == "ConnectionError"
    assert two.parent_id == ""
    assert two.project_id == ""
    assert "secret" not in two.model_dump_json()
    assert three.chain_read is True


def test_read_answers_parent_and_project() -> None:
    chain = _ChainReader()
    result = _Handler(_Tracker(), chain).handle(
        ModelCreateTicketRequest(operation="read", ticket_id="OMN-2")  # type: ignore[arg-type]
    )
    assert result.status == "read"
    assert result.chain_read is True
    assert (result.parent_id, result.project_id, result.project_name) == (
        "OMN-1",
        "proj-1",
        "Goal project",
    )


def test_read_with_an_unread_chain_still_answers_the_ticket() -> None:
    result = _Handler(_Tracker(), _ChainReader(broken={"OMN-2"})).handle(
        ModelCreateTicketRequest(operation="read", ticket_id="OMN-2")  # type: ignore[arg-type]
    )
    assert result.status == "read"
    assert result.ticket_id == "OMN-2"
    assert result.chain_read is False
    assert result.parent_id == ""


def test_the_gateway_reads_a_chain_with_one_issue_query() -> None:
    gateway = LinearTicketHttpGateway("not-a-real-key")
    sent: list[dict[str, object]] = []

    def post(query: str, variables: dict[str, object]) -> object:
        sent.append({"query": query, "variables": variables})
        return {
            "data": {
                "issue": {
                    "identifier": "OMN-2",
                    "parent": {"identifier": "OMN-1"},
                    "project": {"id": "proj-1", "name": "Goal project"},
                }
            }
        }

    gateway._post = post  # type: ignore[method-assign]
    assert gateway.read_chain("OMN-2") == ("OMN-1", "proj-1", "Goal project")
    assert sent[0]["variables"] == {"identifier": "OMN-2"}
    assert "parent" in str(sent[0]["query"])
    assert "project" in str(sent[0]["query"])

    def post_none(query: str, variables: dict[str, object]) -> object:
        return {
            "data": {"issue": {"identifier": "OMN-3", "parent": None, "project": None}}
        }

    gateway._post = post_none  # type: ignore[method-assign]
    assert gateway.read_chain("OMN-3") == ("", "", "")

    def post_missing(query: str, variables: dict[str, object]) -> object:
        return {"data": {"issue": None}}

    gateway._post = post_missing  # type: ignore[method-assign]
    with pytest.raises(LookupError):
        gateway.read_chain("OMN-404")
