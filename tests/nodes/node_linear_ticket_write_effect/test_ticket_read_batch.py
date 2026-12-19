# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node reads N tickets in one request (OMN-27938).

The orchestrator fill tick read each queued line's ticket with one bus call, so a busy
bus left lines unread. ``read_batch`` answers every requested ticket in one request, and a
ticket the node cannot read is marked unread without failing the others.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.test_compact_result import _handler, _Tracker

pytestmark = pytest.mark.unit


class _FlakyTracker(_Tracker):
    """Reads fail for named tickets: one raises, one never answers."""

    def __init__(self, broken: set[str], hanging: set[str] | None = None) -> None:
        super().__init__()
        self.broken = broken
        self.hanging = hanging or set()

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        if issue_id in self.hanging:
            await asyncio.sleep(3600)
        if issue_id in self.broken:
            raise ConnectionError("secret-header-value")
        return await super().get_issue(issue_id)


def _batch(ids: list[str], **fields: object) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ids, **fields}
    )


def test_ticket_read_batch_returns_per_ticket_results() -> None:
    ids = ["OMN-1", "OMN-2", "OMN-3", "OMN-4"]
    result = _handler(_FlakyTracker({"OMN-2"})).handle(_batch(ids))
    assert result.operation is EnumTicketOperation.READ_BATCH
    assert [e.ticket_id for e in result.batch] == ids
    assert [e.read for e in result.batch] == [True, False, True, True]
    unread = result.batch[1]
    assert unread.unread_reason == "ConnectionError"
    assert "secret" not in unread.model_dump_json()
    assert result.batch[0].ticket_status == "Backlog"


def test_ticket_read_batch_marks_a_hanging_ticket_unread() -> None:
    result = _handler(_FlakyTracker(set(), {"OMN-2"})).handle(
        _batch(["OMN-1", "OMN-2"], read_timeout_s=0.05)
    )
    assert [(e.ticket_id, e.read) for e in result.batch] == [
        ("OMN-1", True),
        ("OMN-2", False),
    ]
    assert result.batch[1].unread_reason == "timeout"


def test_ticket_read_batch_request_is_validated() -> None:
    for bad in ([], ["not-a-ticket"], [f"OMN-{n}" for n in range(1, 202)]):
        with pytest.raises(ValidationError):
            _batch(bad)
    with pytest.raises(ValidationError):
        ModelCreateTicketRequest.model_validate(
            {"operation": "read", "ticket_id": "OMN-1", "ticket_ids": ["OMN-2"]}
        )


async def test_ticket_read_batch_through_the_effect_is_one_terminal_and_never_replayed() -> (
    None
):
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _handler(_FlakyTracker({"OMN-2"}))
    )
    request = ModelTicketWriteRequest.model_validate(
        {
            "operation": "read_batch",
            "ticket_ids": ["OMN-1", "OMN-2"],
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
        assert [e.read for e in terminal.result.batch] == [True, False]


# --- the recorded 04:34:44Z fill state -------------------------------------------------
QUEUED = 53
HELD_UNREAD_RECORDED = 32
KEPT_RECORDED = QUEUED - HELD_UNREAD_RECORDED  # 21
READ_LIMIT_S = 90.0
# A busy bus answers one read call in about this many seconds: 21 fit in the 90 s limit.
BUSY_BUS_CALL_S = 4.2


class _BusyBus:
    """A virtual-clock bus that serves one request at a time, as the recorded busy bus did."""

    def __init__(self) -> None:
        self.clock = 0.0
        self.requests = 0

    def serve(self) -> float:
        self.requests += 1
        self.clock += BUSY_BUS_CALL_S
        return self.clock


def _queued_ids() -> list[str]:
    return [f"OMN-{27000 + n}" for n in range(QUEUED)]


def _read_one_call_per_ticket(bus: _BusyBus, ids: list[str]) -> set[str]:
    """The old fill reader: one read call per ticket; a call past the limit leaves it unread."""
    held = set()
    for ticket_id in ids:
        if bus.serve() > READ_LIMIT_S:
            held.add(ticket_id)
    return held


def _read_batch(bus: _BusyBus, ids: list[str]) -> set[str]:
    """The batch reader: one request to the real node; it answers once the bus serves it."""
    done_at = bus.serve()
    result = _handler(_Tracker()).handle(_batch(ids))
    if done_at > READ_LIMIT_S:
        return set(ids)
    return {e.ticket_id for e in result.batch if not e.read}


def test_recorded_fill_held_unread_batch_old_reader_holds_32_of_53() -> None:
    bus = _BusyBus()
    held = _read_one_call_per_ticket(bus, _queued_ids())
    assert len(held) == HELD_UNREAD_RECORDED
    assert QUEUED - len(held) == KEPT_RECORDED
    assert bus.requests == QUEUED


def test_recorded_fill_held_unread_batch_batch_reader_holds_none() -> None:
    bus = _BusyBus()
    assert _read_batch(bus, _queued_ids()) == set()
    assert bus.requests == 1


def test_recorded_fill_held_unread_batch_holds_only_what_the_node_cannot_read() -> None:
    ids = _queued_ids()
    result = _handler(_FlakyTracker({ids[7], ids[40]})).handle(_batch(ids))
    assert {e.ticket_id for e in result.batch if not e.read} == {ids[7], ids[40]}
    assert sum(e.read for e in result.batch) == QUEUED - 2
