# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read and each read_batch entry cost exactly one Linear request (OMN-27938 AC5).

Before this, one read sent the issue, chain, history, relations and viewer queries apart.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.handlers.ticket.ticket_snapshot_query import snapshot_from
from omnimarket.models.model_ticket_io import ModelCreateTicketRequest
from tests.nodes.node_create_ticket.linear_wire_fake import Handler, Linear, use_store

pytestmark = pytest.mark.unit


def _request(**fields: object) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest.model_validate(fields)


def test_one_read_is_one_request_and_answers_every_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linear = Linear(monkeypatch)
    use_store(monkeypatch, None)
    result = Handler().handle(_request(operation="read", ticket_id="OMN-2"))
    assert linear.count == 1
    assert (result.ticket_status, result.assignee) == ("Backlog", "Someone")
    # Two people can share a display name, so a read also names the assignee's id.
    assert result.assignee_id == "user-1"
    # The fake answers the id whatever is asked, so the query itself must ask for it.
    assert "assignee { id name }" in str(linear.requests[0]["query"])
    assert (result.chain_read, result.parent_id, result.project_name) == (
        True,
        "OMN-1",
        "Goal",
    )
    assert result.relations_read
    assert [c.ticket_id for c in result.children or []] == ["OMN-9"]
    assert result.attachment_urls == ["https://example.invalid/pr/1"]
    assert result.state_history_read
    assert [t.to_state for t in result.state_history or []] == ["Backlog"]
    assert result.writer_id == "writer-1"
    assert result.description_body == "body"


def test_a_read_batch_of_five_is_five_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linear = Linear(monkeypatch)
    use_store(monkeypatch, None)
    ids = [f"OMN-{n}" for n in range(10, 15)]
    result = Handler().handle(_request(operation="read_batch", ticket_ids=ids))
    assert linear.count == 5
    assert [(e.ticket_id, e.read, e.chain_read) for e in result.batch] == [
        (ticket_id, True, True) for ticket_id in ids
    ]
    assert {e.parent_id for e in result.batch} == {"OMN-1"}
    assert {(e.assignee, e.assignee_id) for e in result.batch} == {
        ("Someone", "user-1")
    }


def test_only_a_further_history_page_adds_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linear = Linear(monkeypatch)
    linear.history_pages = 3
    use_store(monkeypatch, None)
    result = Handler().handle(_request(operation="read", ticket_id="OMN-2"))
    assert linear.count == 3
    assert len(result.state_history or []) == 3


@pytest.mark.parametrize("assignee", [None, {}])
def test_an_unassigned_ticket_has_no_assignee_id(
    assignee: dict[str, str] | None,
) -> None:
    found = snapshot_from(
        {"issue": {"identifier": "OMN-2", "assignee": assignee}},
        "OMN-2",
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert (found.assignee, found.assignee_id) == ("", "")
