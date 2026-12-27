# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rate-limit refusal carries retry_at, and nothing is sent until then (OMN-27938 AC7).

The 429 is Linear's documented answer: Retry-After in seconds and
X-RateLimit-Requests-Reset in UTC epoch milliseconds.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.linear_wire_fake import (
    NOW,
    Clock,
    Handler,
    Linear,
    use_store,
)

pytestmark = pytest.mark.unit

_RETRY_AFTER = {"Retry-After": "120", "X-RateLimit-Requests-Remaining": "0"}
_RESET = NOW + timedelta(seconds=900)
_RESET_ONLY = {"X-RateLimit-Requests-Reset": str(int(_RESET.timestamp() * 1000))}


class _Node:
    def __init__(self) -> None:
        self.clock = Clock()
        self.copies = TicketReadCopies(clock=self.clock)

    def handle(self, **fields: object) -> ModelCreateTicketResult:
        return Handler(read_copies=self.copies).handle(
            ModelCreateTicketRequest.model_validate(fields)
        )

    def read(self, **fields: object) -> ModelCreateTicketResult:
        return self.handle(operation="read", ticket_id="OMN-2", **fields)

    def effect(self, **fields: object) -> object:
        effect = HandlerLinearTicketWriteEffect(
            handler_factory=lambda _lane: Handler(read_copies=self.copies)
        )
        request = ModelTicketWriteRequest.model_validate(
            {
                "correlation_id": uuid4(),
                "idempotency_key": str(uuid4()),
                "requested_by_lane": "lane-1",
                **fields,
            }
        )
        return asyncio.run(effect.handle(request))


@pytest.fixture
def linear(monkeypatch: pytest.MonkeyPatch) -> Linear:
    use_store(monkeypatch, {"read_copy_max_age_ceiling_s": 900})
    return Linear(monkeypatch)


@pytest.mark.parametrize(
    ("headers", "retry_at"),
    [(_RETRY_AFTER, NOW + timedelta(seconds=120)), (_RESET_ONLY, _RESET)],
)
def test_the_refusal_names_when_the_allowance_returns(
    linear: Linear, headers: dict[str, str], retry_at: object
) -> None:
    linear.limited = headers
    node = _Node()
    with pytest.raises(TicketRateLimitedError) as refused:
        node.read()
    assert refused.value.retry_at == retry_at
    assert linear.count == 1


def test_until_retry_at_no_request_is_sent(linear: Linear) -> None:
    linear.limited = _RETRY_AFTER
    node = _Node()
    with pytest.raises(TicketRateLimitedError):
        node.read()
    linear.limited = None
    node.clock.advance(119)
    for fields in (
        {"operation": "read", "ticket_id": "OMN-3"},
        {"operation": "comment", "ticket_id": "OMN-3", "body": "b"},
        {"operation": "search", "query": "q"},
    ):
        with pytest.raises(TicketRateLimitedError) as refused:
            node.handle(**fields)
        assert refused.value.retry_at == NOW + timedelta(seconds=120)
    assert linear.count == 1
    node.clock.advance(2)
    assert node.read().ticket_id == "OMN-2"
    assert linear.count == 2


def test_a_blocked_node_answers_from_the_shared_copy(linear: Linear) -> None:
    node = _Node()
    node.read()
    linear.limited = _RETRY_AFTER
    with pytest.raises(TicketRateLimitedError):
        node.handle(operation="read", ticket_id="OMN-3")
    sent = linear.count
    assert node.read(max_age_s=600).age_s == 0.0
    batch = node.handle(
        operation="read_batch", ticket_ids=["OMN-2", "OMN-4"], max_age_s=600
    ).batch
    assert linear.count == sent
    assert [(e.read, e.retry_at) for e in batch] == [
        (True, None),
        (False, NOW + timedelta(seconds=120)),
    ]


def test_each_unread_batch_entry_carries_retry_at(linear: Linear) -> None:
    linear.limited = _RETRY_AFTER
    node = _Node()
    ids = [f"OMN-{n}" for n in range(10, 30)]
    batch = node.handle(operation="read_batch", ticket_ids=ids).batch
    assert {(e.read, e.unread_reason, e.retry_at) for e in batch} == {
        (False, "rate_limited", NOW + timedelta(seconds=120))
    }
    assert linear.count < len(ids)


def test_the_failed_terminal_and_the_batch_terminal_carry_retry_at(
    linear: Linear,
) -> None:
    linear.limited = _RETRY_AFTER
    node = _Node()
    failed = node.effect(operation="read", ticket_id="OMN-2")
    assert isinstance(failed, ModelTicketWriteFailed)
    assert failed.reason == "rate_limited"
    # What `onex ticket` prints is this payload.
    assert json.loads(failed.model_dump_json())["retry_at"] == "2026-12-24T20:02:00Z"
    done = node.effect(operation="read_batch", ticket_ids=["OMN-3"])
    assert isinstance(done, ModelTicketWriteCompleted)
    entry = json.loads(done.model_dump_json())["result"]["batch"][0]
    assert entry["retry_at"] == "2026-12-24T20:02:00Z"
    assert linear.count == 1


def test_a_429_with_no_time_header_blocks_nothing(linear: Linear) -> None:
    linear.limited = {}
    node = _Node()
    for _ in range(2):
        with pytest.raises(TicketRateLimitedError) as refused:
            node.read()
        assert refused.value.retry_at is None
    assert linear.count == 2
