# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node searches tickets by text so a lane can check for duplicates (OMN-27958).

The node offered create, read, read-batch, comment, transition and append-criteria and no
search, so a lane minting a ticket had no route to the duplicate search that the create
procedure requires, and three tickets were minted without one.
"""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import uuid4

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelTicketSearchEntry,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    LinearTicketHttpGateway,
    search_filter,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_linear_ticket_write_effect.test_ticket_cli import Bus, install

pytestmark = pytest.mark.unit

# The shape Linear's searchIssues answers with: nodes with a nullable assignee and parent.
RECORDED_ANSWER: dict[str, Any] = {
    "data": {
        "searchIssues": {
            "nodes": [
                {
                    "identifier": "OMN-27955",
                    "title": "Cloud readiness checks read the credential from the cloud dev store",
                    "url": "https://linear.app/omninode/issue/OMN-27955",
                    "state": {"name": "Backlog"},
                    "assignee": {"name": "Operator"},
                    "parent": {"identifier": "OMN-19998"},
                },
                {
                    "identifier": "OMN-1",
                    "title": "Unassigned and parentless",
                    "url": "https://linear.app/omninode/issue/OMN-1",
                    "state": {"name": "Done"},
                    "assignee": None,
                    "parent": None,
                },
            ]
        }
    }
}


class _Gateway(LinearTicketHttpGateway):
    """The real gateway with its transport replaced by a recording one."""

    def __init__(self) -> None:
        super().__init__("not-a-real-key")
        self.posted: list[tuple[str, dict[str, object]]] = []

    def _post(self, query: str, variables: dict[str, object]) -> Any:
        self.posted.append((query, variables))
        return RECORDED_ANSWER


def _search(**fields: object) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest.model_validate(
        {"operation": "search", "query": "cloud readiness", **fields}
    )


def test_ticket_search_returns_one_entry_per_match_with_nulls_as_empty() -> None:
    gateway = _Gateway()
    result = HandlerCreateTicket(linear_client=cast(Any, gateway)).handle(_search())
    assert result.operation is EnumTicketOperation.SEARCH
    assert result.status == "searched"
    assert [m.ticket_id for m in result.matches] == ["OMN-27955", "OMN-1"]
    first, second = result.matches
    assert (first.ticket_status, first.assignee, first.parent_id) == (
        "Backlog",
        "Operator",
        "OMN-19998",
    )
    assert (second.assignee, second.parent_id, second.ticket_status) == ("", "", "Done")
    assert result.description_body == ""


def test_ticket_search_sends_the_query_the_limit_and_the_team_filter() -> None:
    gateway = _Gateway()
    HandlerCreateTicket(linear_client=cast(Any, gateway)).handle(
        _search(query="  cloud readiness  ", limit=7)
    )
    ((query, variables),) = gateway.posted
    assert "searchIssues" in query
    assert variables["term"] == "cloud readiness"
    assert variables["first"] == 7
    assert variables["filter"] == {"team": {"name": {"eq": "Omninode"}}}


def test_ticket_search_filters_state_parent_and_assignee() -> None:
    assert search_filter(
        team="Omninode", state="Backlog", parent="OMN-19998", assignee="jonah"
    ) == {
        "team": {"name": {"eq": "Omninode"}},
        "state": {"name": {"eqIgnoreCase": "Backlog"}},
        "parent": {"team": {"key": {"eq": "OMN"}}, "number": {"eq": 19998}},
        "assignee": {
            "or": [
                {"name": {"containsIgnoreCase": "jonah"}},
                {"displayName": {"containsIgnoreCase": "jonah"}},
            ]
        },
    }


def test_ticket_search_never_returns_more_than_the_limit() -> None:
    gateway = _Gateway()
    result = HandlerCreateTicket(linear_client=cast(Any, gateway)).handle(
        _search(limit=1)
    )
    assert [m.ticket_id for m in result.matches] == ["OMN-27955"]


@pytest.mark.parametrize(
    "fields",
    [
        {"query": ""},
        {"query": "   "},
        {"limit": 0},
        {"limit": 101},
        {"parent": "not-a-ticket"},
        {"ticket_id": "OMN-1"},
    ],
)
def test_ticket_search_request_is_validated(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _search(**fields)


def test_ticket_search_fields_are_refused_on_other_operations() -> None:
    for extra in ({"query": "x"}, {"assignee": "someone"}):
        with pytest.raises(ValidationError):
            ModelCreateTicketRequest.model_validate(
                {"operation": "read", "ticket_id": "OMN-1", **extra}
            )
    entry = ModelTicketSearchEntry(ticket_id="OMN-1")
    assert entry.parent_id == ""


async def test_ticket_search_through_the_effect_is_never_replayed() -> None:
    gateway = _Gateway()
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: HandlerCreateTicket(
            linear_client=cast(Any, gateway)
        )
    )
    request = ModelTicketWriteRequest.model_validate(
        {
            "operation": "search",
            "query": "cloud readiness",
            "correlation_id": str(uuid4()),
            "requested_by_lane": "lane-a",
            "idempotency_key": "k-1",
        }
    )
    first = await effect.handle(request)
    second = await effect.handle(request)
    for terminal in (first, second):
        assert terminal.outcome == "completed"
        assert terminal.replayed is False
        assert [m.ticket_id for m in terminal.result.matches] == ["OMN-27955", "OMN-1"]
    assert len(gateway.posted) == 2


def test_ticket_cli_search_publishes_the_query_and_filters(monkeypatch) -> None:
    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [
            "search",
            "cloud readiness",
            "--state",
            "Backlog",
            "--parent",
            "OMN-19998",
            "--assignee",
            "jonah",
            "--limit",
            "5",
            "--lane",
            "lane-a",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["receipt"]["terminal_offset"] == "42"
    (command,) = bus.commands
    assert command.operation is EnumTicketOperation.SEARCH
    assert command.query == "cloud readiness"
    assert (command.state, command.parent, command.assignee, command.limit) == (
        "Backlog",
        "OMN-19998",
        "jonah",
        5,
    )


def test_ticket_cli_search_defaults_to_no_filters_and_a_limit_of_twenty(
    monkeypatch,
) -> None:
    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group, ["search", "duplicate check", "--lane", "lane-a"]
    )
    assert result.exit_code == 0, result.output
    (command,) = bus.commands
    assert (command.state, command.parent, command.assignee) == ("", None, "")
    assert command.limit == 20


def test_ticket_cli_search_refuses_a_limit_outside_one_to_one_hundred(
    monkeypatch,
) -> None:
    bus = Bus()
    install(monkeypatch, bus)
    for limit in ("0", "101"):
        result = CliRunner().invoke(
            ticket_cli.ticket_group,
            ["search", "x", "--limit", limit, "--lane", "lane-a"],
        )
        assert result.exit_code == 2
    assert bus.commands == []


def test_ticket_cli_lists_search_beside_the_other_operations() -> None:
    assert "search" in ticket_cli.ticket_group.commands


def test_ticket_search_node_main_prints_the_matches(monkeypatch, capsys) -> None:
    from omnimarket.nodes.node_create_ticket import __main__ as node_main
    from omnimarket.nodes.node_create_ticket.container import container_create_ticket

    gateway = _Gateway()
    monkeypatch.setattr(
        container_create_ticket,
        "build_handler_create_ticket",
        lambda: HandlerCreateTicket(linear_client=cast(Any, gateway)),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["node_create_ticket", "--operation", "search", "--query", "cloud readiness"],
    )
    node_main.main()
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "searched"
    assert [m["ticket_id"] for m in printed["matches"]] == ["OMN-27955", "OMN-1"]
