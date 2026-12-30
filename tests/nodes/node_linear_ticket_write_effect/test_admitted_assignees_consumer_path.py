# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27663 AC2: the admitted-assignee set through the consumer path.

The consumer handler (node_linear_ticket_write_effect) runs the real ticket core. A
lane sends append_criteria with no requesting_principal for a ticket the operator
holds; it is admitted only when that assignee is in
ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.test_compact_result import _AC2, _handler, _Tracker

pytestmark = pytest.mark.unit

_ENV = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"


def _request(operation: str, **fields: object) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": operation,
            "ticket_id": "OMN-91002",
            "correlation_id": str(uuid4()),
            "requested_by_lane": "lane-a",
            "idempotency_key": f"{operation}-{uuid4()}",
            **fields,
        }
    )


def _append() -> ModelTicketWriteRequest:
    return _request("append_criteria", criterion_label="AC2", criterion_line=_AC2)


def _consumer(tracker: _Tracker) -> HandlerLinearTicketWriteEffect:
    return HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _handler(tracker)
    )


async def test_assignee_in_admitted_set_gets_append_result_with_no_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ENV, "Someone-Else, operator-name")
    tracker = _Tracker(assignee="operator-name")
    terminal = await _consumer(tracker).handle(_append())
    assert terminal.outcome == "completed"
    assert terminal.result.ok is True
    assert terminal.result.status == "criteria_appended"
    assert terminal.result.lines_added == [_AC2]
    assert tracker.updates != []


@pytest.mark.parametrize("value", ["someone-else", "", " , ", None])
async def test_assignee_outside_or_empty_set_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(_ENV, raising=False)
    else:
        monkeypatch.setenv(_ENV, value)
    tracker = _Tracker(assignee="operator-name")
    terminal = await _consumer(tracker).handle(_append())
    assert terminal.outcome == "failed"
    assert terminal.reason == "assigned_to_other_principal"
    assert tracker.updates == []


async def test_comment_stays_admitted_with_an_empty_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    tracker = _Tracker(assignee="operator-name")
    terminal = await _consumer(tracker).handle(
        _request("comment", body="actor: x (sonnet)\nnote")
    )
    assert terminal.outcome == "completed"
    assert terminal.result.ok is True
    assert tracker.comments != []
