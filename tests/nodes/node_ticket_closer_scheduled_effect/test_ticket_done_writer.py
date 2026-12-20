# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer write needs two linked acknowledgements and a fresh read (OMN-24301)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_closer import ModelCloserWriteReceipt
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    BusTicketDoneWriter,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_ticket_reader import (
    LANE,
    Call,
)

pytestmark = pytest.mark.unit

WRITE_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"
)


def mark(call: Call, ticket_id: str = "OMN-1") -> ModelCloserWriteReceipt:
    return BusTicketDoneWriter(call).mark_done(
        ticket_id,
        state="Done",
        lane=LANE,
        evidence="dod_verify total=2",
    )


def test_golden_comments_the_evidence_then_transitions() -> None:
    call = Call(state="Done")
    assert mark(call).ok is True
    assert [r.operation.value for r in call.requests] == [
        "comment",
        "transition",
        "read",
    ]
    comment, transition, read = call.requests
    assert comment.ticket_id == transition.ticket_id == read.ticket_id == "OMN-1"
    assert comment.body.startswith("actor: ticket-closer-fixture (node)\n")
    assert "dod_verify total=2" in comment.body
    assert transition.state == "Done"
    assert (
        comment.requested_by_lane
        == transition.requested_by_lane
        == read.requested_by_lane
        == LANE
    )


@pytest.mark.parametrize("op", ["comment", "transition"])
def test_seam_a_done_refusal_from_the_write_node_reads_with_its_cause(op: str) -> None:
    call = Call(op, "refusal", state="Done")
    receipt = mark(call)
    assert receipt.ok is False
    assert receipt.reason == (
        "done_write_refused: dod_verify for OMN-1 is not a PASS (OMN-20368). "
        "[done_write_gate_refused]"
    )
    assert call.requests[-1].operation.value == op


@pytest.mark.parametrize("op", ["comment", "transition", "read"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeout", None),
        ("empty", None),
        ("failure_on_success", None),
        ("result.ticket_id", "OMN-2"),
        ("idempotency_key", "old"),
        ("requested_by_lane", "another"),
        ("operation", "create"),
        ("result.operation", "create"),
        ("result.ok", False),
        ("result.dry_run", True),
        ("correlation_id", "00000000-0000-0000-0000-000000000001"),
        ("receipt.correlation_id", "00000000-0000-0000-0000-000000000001"),
    ],
)
def test_a_missing_or_crossed_acknowledgement_cannot_close(
    op: str, field: str, value: JsonValue
) -> None:
    call = Call(op, field, value, state="Done")
    receipt = mark(call)
    assert not receipt.ok
    assert receipt.reason
    assert call.requests[-1].operation.value == op
    assert len(call.answers) == len(call.requests) - int(field == "timeout")


@pytest.mark.parametrize(
    ("op", "field", "value"),
    [
        ("comment", "result.comment_id", None),
        ("transition", "result.ticket_status", None),
        ("transition", "result.ticket_status", "In Progress"),
        ("read", "result.ticket_status", "In Progress"),
        ("read", "replayed", True),
    ],
)
def test_write_requires_a_comment_id_target_state_and_current_read(
    op: str, field: str, value: JsonValue
) -> None:
    call = Call(op, field, value, state="Done")
    assert not mark(call).ok
    assert call.requests[-1].operation.value == op
    assert len(call.answers) == len(call.requests)


def test_a_retried_decision_replays_and_another_ticket_does_not() -> None:
    call = Call(state="Done")
    assert mark(call).ok
    assert mark(call).ok
    assert mark(call, "OMN-2").ok
    keys = [r.idempotency_key for r in call.requests]
    assert len(keys) == 9
    assert keys[:2] == keys[3:5]
    assert len(set(keys)) == 7
    assert len({r.correlation_id for r in call.requests}) == 9
    assert [r.payload["replayed"] for r in call.answers[3:6]] == [True, True, False]


def test_a_lost_transition_reply_never_counts_as_confirmation() -> None:
    call = Call(state="Done")

    def lose_reply(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        answer = call(request)
        if request.operation.value == "transition":
            raise TimeoutError("lost after producing the completion")
        return answer

    writer = BusTicketDoneWriter(lose_reply)
    receipt = writer.mark_done(
        "OMN-1", state="Done", lane=LANE, evidence="dod_verify total=2"
    )
    assert not receipt.ok
    assert [r.operation.value for r in call.requests] == ["comment", "transition"]
    assert call.answers[-1].payload["outcome"] == "completed"
    assert mark(call).ok
    assert [r.payload["replayed"] for r in call.answers[2:]] == [True, True, False]


def test_seam_the_bound_topics_are_the_ticket_write_nodes_declared_pair() -> None:
    loaded = yaml.safe_load(WRITE_CONTRACT.read_text(encoding="utf-8"))
    topics = load_ticket_topics()
    assert topics.command in loaded["event_bus"]["subscribe_topics"]
    assert topics.success in loaded["event_bus"]["publish_topics"]
    assert topics.failure in loaded["event_bus"]["publish_topics"]
