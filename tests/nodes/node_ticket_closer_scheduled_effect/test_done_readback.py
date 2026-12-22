# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cached transition must not certify closure after the ticket reopens."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    BusTicketDoneWriter,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_reader import (
    BusTicketReader,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-1"
LANE = "ticket-closer-fixture"


class Tracker:
    def __init__(self) -> None:
        self.state = "Open"
        self.transitions = 0
        self.comments: list[str] = []

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        assert request.ticket_id == TICKET
        if request.operation is EnumTicketOperation.COMMENT:
            self.comments.append(request.body)
            return ModelCreateTicketResult(
                operation=request.operation,
                status="commented",
                ticket_id=TICKET,
                comment_id=str(len(self.comments)),
            )
        if request.operation is EnumTicketOperation.TRANSITION:
            self.transitions += 1
            self.state = request.state
            status = "transitioned"
        else:
            assert request.operation is EnumTicketOperation.READ
            status = "read"
        return ModelCreateTicketResult(
            operation=request.operation,
            status=status,
            ticket_id=TICKET,
            ticket_status=self.state,
        )


def test_replayed_transition_after_reopen_does_not_certify_done() -> None:
    tracker = Tracker()
    effect = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: tracker)
    topics = load_ticket_topics()
    transitions: list[ModelTicketWriteCompleted] = []
    reads: list[ModelTicketWriteCompleted] = []

    with asyncio.Runner() as runner:

        def call(request: ModelTicketWriteRequest) -> ModelScmTerminal:
            reply = runner.run(effect.handle(request))
            assert isinstance(reply, ModelTicketWriteCompleted)
            if reply.operation is EnumTicketOperation.TRANSITION:
                transitions.append(reply)
            elif reply.operation is EnumTicketOperation.READ:
                reads.append(reply)
            return ModelScmTerminal(
                receipt=ModelScmBusReceipt(
                    correlation_id=request.correlation_id,
                    command_topic=topics.command,
                    command_envelope_id=uuid4(),
                    terminal_topic=topics.success,
                    terminal_envelope_id=uuid4(),
                ),
                failed=False,
                payload=reply.model_dump(mode="json"),
            )

        writer = BusTicketDoneWriter(call)
        reader = BusTicketReader(call, lane=LANE)
        assert reader.read(TICKET) == ("Open", "")
        first = writer.mark_done(TICKET, state="Done", lane=LANE, evidence="revision A")
        assert first.ok
        assert reader.read(TICKET) == ("Done", "")

        # A new comment changes the evidence key. The transition still targets the
        # same state on the same ticket, so the live effect reuses its earlier result.
        tracker.state = "Open"
        previous_keys = {read.idempotency_key for read in reads}
        second = writer.mark_done(
            TICKET, state="Done", lane=LANE, evidence="revision B"
        )
        # Check the writer's fresh observation before performing our own read.
        assert reads[-1].idempotency_key not in previous_keys
        assert not reads[-1].replayed
        assert reads[-1].result.ticket_status == "Open"
        assert reader.read(TICKET) == ("Open", "")

    assert len(tracker.comments) == 2
    assert tracker.comments[0] != tracker.comments[1]
    assert tracker.transitions == 1
    original, replay = transitions
    assert not original.replayed
    assert replay.replayed
    assert replay.idempotency_key == original.idempotency_key
    assert replay.correlation_id != original.correlation_id
    assert replay.result.ticket_status == "Done"
    assert not second.ok
