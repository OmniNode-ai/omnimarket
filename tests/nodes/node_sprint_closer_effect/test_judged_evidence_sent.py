# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer sends the whole evidence its Done was judged on (OMN-28761).

The closer's own client talks to the real write effect and ticket node through the bytes
the bus carries; only the tracker's wire and the bus itself are stand-ins.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearTicketNode,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
)
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    ISSUE_ID,
    OWNER_ID,
    TICKET,
    UPDATED_AT,
    TicketSystem,
    edit,
)
from tests.nodes.node_create_ticket.test_guarded_done_bound_to_judged_ticket import (
    effect,
    system,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    JudgedAnswers,
    Linear,
    approval_of,
    one_criterion,
    passing,
    run_closer,
)

pytestmark = [pytest.mark.unit]

__all__ = ["system"]


class WireBus:
    """Carries each request and answer as JSON text to one write effect."""

    def __init__(self, *, lose_first_transition: bool = False) -> None:
        self.effect = effect()
        self.sent: list[dict[str, Any]] = []
        self.lose = lose_first_transition

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        wire = request.model_dump_json()
        self.sent.append(json.loads(wire))
        if self.lose and request.operation.value == "transition":
            self.lose = False
            raise TicketBusCallError("no answer") from TimeoutError()
        received = ModelTicketWriteRequest.model_validate_json(wire)
        answer = asyncio.run(self.effect.handle(received))
        assert not isinstance(answer, tuple)
        payload = json.loads(answer.model_dump_json())
        failed = payload["outcome"] != "completed"
        topics = load_ticket_topics()
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=uuid4(),
                command_topic=topics.command,
                command_envelope_id=uuid4(),
                terminal_topic=topics.failure if failed else topics.success,
            ),
            failed=failed,
            payload=payload,
        )

    def transitions(self) -> list[dict[str, Any]]:
        return [s for s in self.sent if s["operation"] == "transition"]


def closer(bus: WireBus, state_dir: Path) -> LinearTicketNode:
    return LinearTicketNode(
        BusTicketCall(call=bus, approval=approval_of(TICKET)), state_dir
    )


def evidence(node: LinearTicketNode) -> ModelExpectedTicket:
    read = node.read_issue(TICKET).read
    assert read is not None
    assert read.judged is not None
    return read.judged


@pytest.mark.parametrize("assignee_id", [OWNER_ID, None], ids=["owned", "unassigned"])
def test_judged_evidence_sent_whole_through_serialization(
    system: TicketSystem, tmp_path: Path, assignee_id: str | None
) -> None:
    if assignee_id is None:
        system.owner = None
    bus = WireBus()
    node = closer(bus, tmp_path)
    node.set_done(TICKET, evidence(node))
    assert bus.sent[0]["judging"] is True
    (done,) = bus.transitions()
    assert done["expected"] == {
        "issue_id": ISSUE_ID,
        "state_id": "st-review",
        "assignee_id": assignee_id,
        "updated_at": UPDATED_AT,
    }
    assert len(system.mutations) == 1


def test_a_retry_after_a_time_limit_carries_the_same_evidence(
    system: TicketSystem, tmp_path: Path
) -> None:
    bus = WireBus(lose_first_transition=True)
    node = closer(bus, tmp_path)
    node.set_done(TICKET, evidence(node))
    first, second = bus.transitions()
    assert first["expected"] == second["expected"]
    assert first["idempotency_key"] == second["idempotency_key"]
    assert len(system.mutations) == 1


def test_judged_evidence_sent_is_the_evidence_of_the_read_not_of_now(
    system: TicketSystem, tmp_path: Path
) -> None:
    bus = WireBus()
    node = closer(bus, tmp_path)
    judged = evidence(node)
    system.touch()
    with pytest.raises(RuntimeError, match="done_expected_changed"):
        node.set_done(TICKET, judged)
    assert system.mutations == []


def test_no_judged_evidence_sent_when_the_time_was_not_read(
    system: TicketSystem, tmp_path: Path
) -> None:
    system.spoil[("GetTicketSnapshot", 1)] = edit(
        lambda body: body["data"]["issue"].pop("updatedAt")
    )
    bus = WireBus()
    node = closer(bus, tmp_path)
    read = node.read_issue(TICKET).read
    assert read is not None
    assert read.judged is None
    with pytest.raises(RuntimeError, match="evidence not read"):
        node.set_done(TICKET, read.judged)
    assert bus.transitions() == []


def test_a_closer_run_with_no_judged_evidence_sends_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ordinary = JudgedAnswers._read

    def unjudged(self: JudgedAnswers, request: Any) -> Any:
        return ordinary(self, request).model_copy(update={"judged": None})

    monkeypatch.setattr(JudgedAnswers, "_read", unjudged)
    tracker = Linear(one_criterion())
    with pytest.raises(RuntimeError, match="set Done not sent"):
        run_closer(tracker, passing(), tmp_path)
    assert tracker.writes == []
