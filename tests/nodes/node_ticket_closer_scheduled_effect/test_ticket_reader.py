# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled closer needs the answer to this read of this ticket (OMN-24301)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_reader import (
    BusTicketReader,
)

pytestmark = pytest.mark.unit

TOPICS = load_ticket_topics()
LANE = "ticket-closer-fixture"
BODY = "- [ ] AC1: it works -- falsifier: a test\n"


class Call:
    """Answer the request as the ticket effect does, then disturb one wire field."""

    def __init__(
        self,
        at: str = "read",
        field: str = "",
        value: JsonValue = None,
        *,
        state: str = "In Progress",
    ) -> None:
        self.at, self.field, self.value = at, field, value
        self.state = state
        self.requests: list[ModelTicketWriteRequest] = []
        self.answers: list[ModelScmTerminal] = []

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        self.requests.append(request)
        op = request.operation.value
        fault = self.field if self.at == op else ""
        if fault == "timeout":
            raise TimeoutError("no terminal")
        terminal = self._terminal(request, fault)
        self.answers.append(terminal)
        return terminal

    def _terminal(
        self, request: ModelTicketWriteRequest, fault: str
    ) -> ModelScmTerminal:
        assert request.ticket_id
        op = request.operation.value
        model: ModelTicketWriteCompleted | ModelTicketWriteFailed
        failed = fault == "refusal"
        if fault in {"refusal", "failure_on_success"}:
            model = ModelTicketWriteFailed(
                correlation_id=request.correlation_id,
                operation=request.operation,
                idempotency_key=request.idempotency_key,
                requested_by_lane=request.requested_by_lane,
                requested_by_run=request.requested_by_run,
                reason="done_write_refused",
                terminal_failure_cause="dod_verify for OMN-1 is not a PASS (OMN-20368).",
                finding_codes=["done_write_gate_refused"],
            )
        else:
            model = ModelTicketWriteCompleted(
                correlation_id=request.correlation_id,
                operation=request.operation,
                idempotency_key=request.idempotency_key,
                requested_by_lane=request.requested_by_lane,
                requested_by_run=request.requested_by_run,
                replayed=op != "read"
                and any(
                    prior.idempotency_key == request.idempotency_key
                    for prior in self.requests[:-1]
                ),
                result=ModelCreateTicketResult(
                    operation=request.operation,
                    ticket_id=request.ticket_id,
                    team=request.team,
                    status={
                        "comment": "commented",
                        "transition": "transitioned",
                        "read": "read",
                    }[op],
                    ticket_status=self.state if op == "read" else request.state,
                    description_body=BODY if op == "read" else "",
                    comment_id="comment-123" if op == "comment" else "",
                ),
            )
        payload = model.model_dump(mode="json")
        receipt = ModelScmBusReceipt(
            correlation_id=request.correlation_id,
            command_topic=TOPICS.command,
            command_envelope_id=uuid4(),
            terminal_envelope_id=uuid4(),
            terminal_topic=TOPICS.failure
            if failed and TOPICS.failure
            else TOPICS.success,
        )
        if fault == "empty":
            payload = {}
        elif fault.startswith("receipt."):
            value = (
                UUID(str(self.value))
                if fault == "receipt.correlation_id"
                else self.value
            )
            receipt = receipt.model_copy(update={fault.removeprefix("receipt."): value})
        elif fault.startswith("result."):
            key = fault.removeprefix("result.")
            if self.value is None:
                payload["result"].pop(key)
            else:
                payload["result"][key] = self.value
        elif fault and fault not in {"refusal", "failure_on_success"}:
            payload[fault] = self.value
        return ModelScmTerminal(receipt=receipt, failed=failed, payload=payload)


def reader(call: Call) -> BusTicketReader:
    return BusTicketReader(call, lane=LANE)


def test_golden_a_completed_read_returns_the_state_and_the_description() -> None:
    call = Call()
    found = reader(call).read("OMN-1")
    assert found == ("In Progress", BODY)
    sent = call.requests[0]
    assert sent.operation.value == "read"
    assert sent.ticket_id == "OMN-1"
    assert sent.requested_by_lane == LANE


def test_each_read_carries_its_own_key_so_the_answer_is_not_replayed() -> None:
    call = Call()
    found = reader(call)
    assert found.read("OMN-1") == found.read("OMN-1") == ("In Progress", BODY)
    assert call.requests[0].idempotency_key != call.requests[1].idempotency_key
    assert call.requests[0].correlation_id != call.requests[1].correlation_id


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("empty", None),
        ("refusal", None),
        ("timeout", None),
        ("failure_on_success", None),
        ("result.ticket_status", None),
        ("result.ticket_status", ""),
        ("result.description_body", None),
        ("result.assignee", None),
        ("result.ok", None),
        ("result.dry_run", None),
        ("result.ticket_id", "OMN-2"),
        ("operation", "comment"),
        ("result.operation", "comment"),
        ("result.status", "transitioned"),
        ("requested_by_lane", "another"),
        ("requested_by_run", "other-run"),
        ("idempotency_key", "old"),
        ("correlation_id", "00000000-0000-0000-0000-000000000001"),
        ("receipt.correlation_id", "00000000-0000-0000-0000-000000000001"),
        ("receipt.terminal_topic", "another"),
        ("receipt.command_topic", "another"),
        ("result.ok", False),
        ("result.dry_run", True),
        ("replayed", True),
    ],
)
def test_an_unbound_or_incomplete_answer_is_unread(
    field: str, value: JsonValue
) -> None:
    call = Call("read", field, value)
    port = reader(call)
    assert port.read("OMN-1") is None
    assert port.last_failure
    assert len(call.answers) == int(field != "timeout")


def test_failing_control_an_empty_answer_fails_the_none_assertion() -> None:
    class Broken:
        def read(self, ticket_id: str) -> tuple[str, str] | None:
            return ("", "")

    with pytest.raises(AssertionError):
        assert Broken().read("OMN-1") is None
