# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's read and read_batch answer a ticket's parent and project (OMN-28009).

The landing controller runs on a host that holds no Linear key (a key never sits on a lab host),
so it reads a ticket's chain through this node over the bus. The answer must say which tickets'
chains were read: an empty parent on a chain that was never read is not "no parent".
"""

from __future__ import annotations

from typing import Any, Never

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

    def read_chain(
        self, ticket_id: str, *, expected_assignee: str | None = None
    ) -> tuple[str, str, str]:
        assert expected_assignee is None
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

    def _get_history_reader(self) -> Never:
        raise ConnectionError("history offline in the chain fixture")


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
        ModelCreateTicketRequest.model_validate(
            {"operation": "read", "ticket_id": "OMN-2"}
        )
    )
    assert result.status == "read"
    assert result.chain_read is True
    assert result.state_history_read is False
    assert result.state_history_unread_reason == "ConnectionError"
    assert (result.parent_id, result.project_id, result.project_name) == (
        "OMN-1",
        "proj-1",
        "Goal project",
    )


def test_read_with_an_unread_chain_still_answers_the_ticket() -> None:
    result = _Handler(_Tracker(), _ChainReader(broken={"OMN-2"})).handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "read", "ticket_id": "OMN-2"}
        )
    )
    assert result.status == "read"
    assert result.ticket_id == "OMN-2"
    assert result.chain_read is False
    assert result.parent_id == ""


class _Gateway(LinearTicketHttpGateway):
    """Record each query and reply from a fixed document."""

    def __init__(self, answer: object) -> None:
        super().__init__("not-a-real-key")
        self.answer = answer
        self.sent: list[dict[str, object]] = []

    def _post(self, query: str, variables: dict[str, object]) -> Any:
        self.sent.append({"query": query, "variables": variables})
        return self.answer


def test_the_gateway_reads_a_chain_with_one_issue_query() -> None:
    gateway = _Gateway(
        {
            "data": {
                "issue": {
                    "identifier": "OMN-2",
                    "parent": {"identifier": "OMN-1"},
                    "project": {"id": "proj-1", "name": "Goal project"},
                }
            }
        }
    )
    assert gateway.read_chain("OMN-2") == ("OMN-1", "proj-1", "Goal project")
    assert gateway.sent[0]["variables"] == {"identifier": "OMN-2"}
    assert "parent" in str(gateway.sent[0]["query"])
    assert "project" in str(gateway.sent[0]["query"])


def test_the_gateway_reads_no_parent_and_no_project_as_empty() -> None:
    gateway = _Gateway(
        {"data": {"issue": {"identifier": "OMN-3", "parent": None, "project": None}}}
    )
    assert gateway.read_chain("OMN-3") == ("", "", "")


def test_the_gateway_names_a_ticket_linear_does_not_know() -> None:
    with pytest.raises(LookupError):
        _Gateway({"data": {"issue": None}}).read_chain("OMN-404")


def test_assignee_requires_a_matching_second_read() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from omnimarket.models.ticket_write_io import ModelTicketWriteRequest

    tracker = AsyncMock()
    issue = SimpleNamespace(
        identifier="OMN-2",
        assignee=None,
        url="",
        state="In Progress",
        title="T",
        description="Body",
    )
    tracker.get_issue.return_value = issue
    gateway = _Gateway({})
    handler = HandlerCreateTicket(linear_client=gateway, tracker=tracker)

    def read(
        projection: dict[str, object], *, partial: bool = False
    ) -> dict[str, object]:
        answer: dict[str, object] = {
            "data": {"issue": {"identifier": "OMN-2", **projection}}
        }
        if partial:
            answer["errors"] = [{"message": "incomplete"}]
        gateway.sent.clear()
        gateway.answer = answer
        req = ModelTicketWriteRequest.model_validate(
            {
                "operation": "read",
                "ticket_id": "OMN-2",
                "require_assignee_read": True,
                "requested_by_lane": "ticket-read",
                "correlation_id": uuid4(),
                "idempotency_key": str(uuid4()),
            }
        )
        return handler.handle(req.ticket_request()).model_dump(mode="json")

    unread: tuple[dict[str, object], ...] = (
        {},
        {"assignee": {}},
        {"assignee": {"name": "other"}},
        {"identifier": "OMN-1", "assignee": None},
    )
    for bad in unread:
        assert "assignee_read" not in read(bad)
    assert "assignee_read" not in read({"assignee": None}, partial=True)
    unassigned = read({"assignee": None})
    assert unassigned["assignee_read"] is True
    assert unassigned["state_history_read"] is False
    assert unassigned["state_history"] is None
    chain_requests = [
        call["variables"]
        for call in gateway.sent
        if "query GetIssueChain(" in str(call["query"])
    ]
    assert chain_requests == [{"identifier": "OMN-2", "confirm": True}]

    history_only = read({"history": {"nodes": [], "pageInfo": {"hasNextPage": False}}})
    assert history_only["state_history_read"] is True
    assert history_only["state_history"] == []
    assert "assignee_read" not in history_only
    issue.assignee = "operator"
    assert "assignee_read" not in read({"assignee": None})
    assert read({"assignee": {"name": "operator"}})["assignee_read"] is True
    issue.identifier = "OMN-3"
    assert "assignee_read" not in read(
        {"identifier": "OMN-3", "assignee": {"name": "operator"}}
    )


def test_cli_assignee_confirmation_keeps_the_read_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import json
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from click.testing import CliRunner

    from omnimarket.handlers.ticket import ticket_cli
    from omnimarket.models.scm import ModelScmTerminal
    from omnimarket.models.ticket_write_io import ModelTicketWriteRequest

    sent: list[ModelTicketWriteRequest] = []
    proof: dict[str, object] = {}

    async def answer(
        *, request: ModelTicketWriteRequest, **kwargs: object
    ) -> ModelScmTerminal:
        sent.append(request)
        assert kwargs["exclude_unset"] is True
        return ModelScmTerminal.model_validate(
            {
                "receipt": {
                    "correlation_id": request.correlation_id,
                    "command_envelope_id": uuid4(),
                    "command_topic": "request",
                    "terminal_topic": "completion",
                    "terminal_offset": "42",
                },
                "failed": False,
                "payload": {
                    "operation": "read",
                    "outcome": "completed",
                    "correlation_id": str(request.correlation_id),
                    "idempotency_key": request.idempotency_key,
                    "requested_by_lane": request.requested_by_lane,
                    "requested_by_run": request.requested_by_run,
                    "result": {
                        "operation": "read",
                        "status": "read",
                        "ticket_id": "OMN-2",
                        "assignee": "",
                        **proof,
                    },
                },
            }
        )

    monkeypatch.setattr(ticket_cli, "_open_bus", MagicMock())
    monkeypatch.setattr(
        ticket_cli, "ScmBusCaller", lambda _: SimpleNamespace(call_topics=answer)
    )
    runner = CliRunner()
    args = ["read", "OMN-2", "--lane", "lane-a", "--run", "run-a"]
    assert runner.invoke(ticket_cli.ticket_group, args).exit_code == 0
    identity = {
        "operation": "read",
        "ticket_id": "OMN-2",
        "requested_by_lane": "lane-a",
        "requested_by_run": "run-a",
        "dry_run": False,
    }
    assert (
        sent[0].idempotency_key
        == hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    )
    assert "require_assignee_read" not in sent[0].model_fields_set
    args.append("--require-assignee-read")
    unconfirmed: tuple[dict[str, object], ...] = (
        {},
        {"assignee_read": "true"},
        {"assignee_read": True, "ticket_id": "OMN-3"},
    )
    for invalid in unconfirmed:
        proof = invalid
        refused = runner.invoke(ticket_cli.ticket_group, args)
        assert refused.exit_code == 1
        assert "did not confirm" in refused.stderr
        assert json.loads(refused.stdout)["receipt"]["terminal_offset"] == "42"
    proof = {"assignee_read": True}
    assert runner.invoke(ticket_cli.ticket_group, args).exit_code == 0
    assert sent[-1].require_assignee_read
    assert sent[-1].idempotency_key != sent[0].idempotency_key
    assert (
        runner.invoke(ticket_cli.ticket_group, ["read-batch", *args[1:]]).exit_code == 2
    )
