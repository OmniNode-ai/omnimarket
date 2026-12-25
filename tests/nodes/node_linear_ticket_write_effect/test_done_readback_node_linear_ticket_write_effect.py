# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done write counts only when it is read back, else the prior state is restored (OMN-28270)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelTicketStateTransition,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    ModelTicketGuardDecision,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-90001"
STATES = {"In Review": "started", "Done": "completed", "Canceled": "canceled"}


class Board:
    """One ticket's state and history, and what a write does to them."""

    def __init__(
        self,
        *,
        history_records: bool = True,
        history_readable: bool = True,
        after_write: str | None = None,
        restore_lands: bool = True,
    ) -> None:
        self.state = "In Review"
        self.history: list[ModelTicketStateTransition] = []
        self.history_records = history_records
        self.history_readable = history_readable
        self.after_write = after_write
        self.restore_lands = restore_lands
        self.writes: list[str] = []
        self.comments: list[str] = []

    def move(self, to: str) -> None:
        stamp = datetime(2026, 12, 24, tzinfo=UTC) + timedelta(
            seconds=len(self.history)
        )
        self.history.append(
            ModelTicketStateTransition(
                from_state=self.state,
                from_type=STATES[self.state],
                to_state=to,
                to_type=STATES[to],
                at=stamp,
            )
        )
        self.state = to

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id, description="", assignee="", state=self.state, url=""
        )

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        to = updates["stateId"].removeprefix("id:")
        restore = bool(self.writes)
        self.writes.append(to)
        if restore and not self.restore_lands:
            pass
        elif self.history_records or restore:
            self.move(to)
        else:
            self.state = to
        if not restore and self.after_write:
            self.state = self.after_write
        return await self.get_issue(issue_id)

    async def add_comment(self, issue_id: str, body: str) -> Any:
        self.comments.append(body)

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds

    def resolve_state_id(self, ticket_id: str, state: str) -> str:
        return f"id:{state}"

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        if not self.history_readable:
            raise LookupError("history")
        return list(self.history)

    def create_ticket(self, **_: Any) -> Any:
        raise AssertionError("a transition never creates")


class Guard:
    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        return ModelTicketGuardDecision(admitted=True, reason="", guard_path="/g")


def transition(board: Board, state: str = "Done") -> Any:
    def factory(lane: str) -> HandlerCreateTicket:
        return HandlerCreateTicket(
            linear_client=board,
            tracker=board,
            state_resolver=board,
            ticket_guard=Guard(),
        )

    known = ModelTicketWriteRequest.model_fields
    payload: dict[str, Any] = {
        "operation": EnumTicketOperation.TRANSITION,
        "ticket_id": TICKET,
        "state": state,
        "correlation_id": uuid4(),
        "idempotency_key": str(uuid4()),
        "requested_by_lane": "closer",
        "readback_delay_s": 0.0,
    }
    request = ModelTicketWriteRequest.model_validate(
        {k: v for k, v in payload.items() if k in known}
    )
    effect = HandlerLinearTicketWriteEffect(handler_factory=factory)
    return asyncio.run(effect.handle(request))


def reason(result: Any) -> str:
    assert not isinstance(result, ModelTicketWriteCompleted), "counted as written"
    return str(result.reason)


def test_done_readback_confirmed_counts() -> None:
    board = Board()
    result = transition(board)
    assert isinstance(result, ModelTicketWriteCompleted)
    assert result.result.status == "transitioned"
    assert board.writes == ["Done"]


def test_done_readback_unconfirmed_restores_the_prior_state() -> None:
    board = Board(history_records=False)
    result = transition(board)
    assert reason(result) == "done_unconfirmed_restored"
    assert board.writes == ["Done", "In Review"]
    assert board.state == "In Review"
    assert len(board.comments) == 1


def test_done_readback_restore_that_does_not_land_is_said() -> None:
    board = Board(history_records=False, restore_lands=False)
    result = transition(board)
    assert reason(result) == "done_unconfirmed_restore_failed"
    assert board.writes == ["Done", "In Review"], "a restore is tried once"


def test_done_readback_leaves_a_change_made_in_between() -> None:
    board = Board(history_records=False, after_write="Canceled")
    result = transition(board)
    assert reason(result) == "done_unconfirmed_left_as_changed"
    assert board.writes == ["Done"]
    assert board.state == "Canceled"


def test_done_readback_unreadable_history_writes_nothing() -> None:
    board = Board(history_readable=False)
    result = transition(board)
    assert reason(result) == "done_history_unread"
    assert board.writes == []


def test_done_readback_of_a_ticket_already_done_writes_nothing() -> None:
    board = Board()
    board.move("Done")
    result = transition(board)
    assert reason(result) == "done_already_in_state"
    assert board.writes == []


def test_done_readback_is_only_for_a_done_write() -> None:
    board = Board(history_records=False)
    result = transition(board, "Canceled")
    assert isinstance(result, ModelTicketWriteCompleted)
    assert board.writes == ["Canceled"]
