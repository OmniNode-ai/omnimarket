# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the sprint closer's ticket adapter against the write effect's replay cache."""

from __future__ import annotations

import asyncio
from pathlib import Path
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
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearTicketNode,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_done_readback import (
    TICKET,
    Tracker,
)

pytestmark = pytest.mark.unit


class SprintTracker(Tracker):
    description = ""

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation is EnumTicketOperation.LIST_OPEN:
            assert request.ticket_id is None
            assert request.project == "sprint"
            return ModelCreateTicketResult(
                status="listed",
                operation=request.operation,
                team=request.team,
                candidate_ids=[TICKET],
            )
        result = super().handle(request)
        if request.operation is EnumTicketOperation.READ:
            return result.model_copy(
                update={"description_body": self.description, "assignee": "Owner"}
            )
        return result


class TicketCall:
    """One write effect instance stays alive across successive sprint activities."""

    def __init__(self, runner: asyncio.Runner | None = None) -> None:
        self.runner = runner
        self.tracker = SprintTracker()
        self.effect = HandlerLinearTicketWriteEffect(
            handler_factory=lambda _lane: self.tracker
        )
        self.replies: list[ModelTicketWriteCompleted] = []
        self.mismatch = False
        self.topics = load_ticket_topics()

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        # Temporal executes the synchronous activity on a worker thread.
        pending = self.effect.handle(request)
        reply = self.runner.run(pending) if self.runner else asyncio.run(pending)
        assert isinstance(reply, ModelTicketWriteCompleted)
        self.replies.append(reply)
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=uuid4() if self.mismatch else request.correlation_id,
                command_topic=self.topics.command,
                command_envelope_id=uuid4(),
                terminal_topic=self.topics.success,
                terminal_envelope_id=uuid4(),
            ),
            failed=False,
            payload=reply.model_dump(mode="json"),
        )


def test_sprint_reopened_ticket_needs_a_current_read_after_replay(
    tmp_path: Path,
) -> None:
    with asyncio.Runner() as runner:
        call = TicketCall(runner)
        client = LinearTicketNode(BusTicketCall(call=call), tmp_path)
        client.comment(TICKET, "actor: sprint-closer-workflow\nrevision A")
        client.set_done(TICKET)
        assert call.tracker.state == "Done"

        call.tracker.state = "Open"
        client.comment(TICKET, "actor: sprint-closer-workflow\nrevision B")
        start = len(call.replies)
        with pytest.raises(RuntimeError, match="fresh read"):
            client.set_done(TICKET)

        replay, observation = call.replies[start:]
        assert replay.operation is EnumTicketOperation.TRANSITION
        assert replay.replayed
        assert replay.result.ticket_status == "Done"
        assert observation.operation is EnumTicketOperation.READ
        assert not observation.replayed
        assert observation.result.ticket_status == "Open"
        assert call.tracker.transitions == 1
        assert len(call.tracker.comments) == 2
        assert client.read_issue(TICKET).state == "Open"


def test_sprint_read_rejects_receipt_for_another_command(tmp_path: Path) -> None:
    with asyncio.Runner() as runner:
        call = TicketCall(runner)
        client = LinearTicketNode(BusTicketCall(call=call), tmp_path)
        assert client.read_issue(TICKET).state == "Open"
        call.mismatch = True
        with pytest.raises(RuntimeError, match="mismatched completion"):
            client.read_issue(TICKET)


def test_sprint_project_listing_needs_no_single_ticket_id(tmp_path: Path) -> None:
    with asyncio.Runner() as runner:
        call = TicketCall(runner)
        client = LinearTicketNode(BusTicketCall(call=call), tmp_path)
        assert client.open_issue_ids("sprint") == [TICKET]
        (listing,) = call.replies
        assert listing.operation is EnumTicketOperation.LIST_OPEN
        assert listing.result.ticket_id == ""
