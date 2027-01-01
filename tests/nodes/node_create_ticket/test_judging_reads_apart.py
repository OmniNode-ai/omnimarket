# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ordinary and judging reads never answer each other (OMN-28761)."""

from __future__ import annotations

import pytest

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    ISSUE_ID,
    OWNER_ID,
    TICKET,
    UPDATED_AT,
    TicketSystem,
)
from tests.nodes.node_create_ticket.linear_wire_fake import use_store
from tests.nodes.node_create_ticket.test_guarded_done_bound_to_judged_ticket import (
    Writer,
    _Guard,
    request,
    system,
)

pytestmark = [pytest.mark.unit]

__all__ = ["system"]


@pytest.fixture(autouse=True)
def copies_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    use_store(monkeypatch, {"read_copy_max_age_ceiling_s": 900})


class Node:
    def __init__(self) -> None:
        self.copies = TicketReadCopies()
        self.writer = Writer(ticket_guard=_Guard(), read_copies=self.copies)

    def read(self, **fields: object) -> ModelCreateTicketResult:
        return self.writer.handle(
            request(operation="read", state="", expected=None, **fields)
        )


def test_an_ordinary_copy_does_not_answer_a_judging_read(
    system: TicketSystem,
) -> None:
    node = Node()
    node.read(max_age_s=600)
    judged = node.read(max_age_s=600, judging=True).judged
    assert len(system.calls) == 2
    assert judged is not None
    assert judged.model_dump() == {
        "issue_id": ISSUE_ID,
        "state_id": "st-review",
        "assignee_id": OWNER_ID,
        "updated_at": UPDATED_AT,
    }


def test_a_judging_read_does_not_answer_an_ordinary_read(
    system: TicketSystem,
) -> None:
    node = Node()
    node.read(max_age_s=600, judging=True)
    assert node.read(max_age_s=600).judged is None
    assert len(system.calls) == 2
    assert node.copies.get(TICKET, 600, full=True) is not None


def test_a_judging_read_joins_no_ordinary_read_in_flight(
    system: TicketSystem,
) -> None:
    node = Node()
    flight, leads = node.copies.begin(TICKET)
    assert leads
    assert node.read(judging=True).judged is not None
    assert len(system.calls) == 1
    assert not flight.done()


def test_an_ordinary_read_joins_no_judging_read_in_flight(
    system: TicketSystem,
) -> None:
    node = Node()
    began: list[bool] = []
    system.before[("GetTicketSnapshot", 1)] = lambda: began.append(
        node.copies.begin(TICKET)[1]
    )
    node.read(judging=True)
    assert began == [True], "no flight stands for the judging read"


@pytest.mark.parametrize("during", ["GetTicketSnapshot", "GetIssueStateHistory"])
def test_a_write_while_a_page_loads_keeps_the_older_copy_out(
    system: TicketSystem, during: str
) -> None:
    node = Node()
    system.person_moves("st-paused")
    system.history_page_size = 1
    system.before[(during, 1)] = lambda: node.copies.drop(TICKET)
    node.read(max_age_s=600)
    assert during in system.calls
    assert node.copies.get(TICKET, 600, full=True) is None
