# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send one request without ``expected`` and record the answer and every tracker call.

It imports only what the code without the guarded Done also has, so the same program
printed ``recorded_without_expected.json`` there.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from uuid import UUID

import pytest

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_requirement_report import (
    EnumRequirementReportStatus,
    ModelRequirementReport,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelTicketGuardDecision,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    OWNER_NAME,
    TICKET,
    Answer,
    TicketSystem,
)

CREATED = "OMN-91002"

# One request of each kind a present caller sends; none names ``expected``.
REQUESTS: dict[str, dict[str, Any]] = {
    "done": {"operation": "transition", "ticket_id": TICKET, "state": "Done"},
    "another_state": {
        "operation": "transition",
        "ticket_id": TICKET,
        "state": "Paused",
    },
    "comment": {"operation": "comment", "ticket_id": TICKET, "body": "one note"},
    "create": {
        "operation": "create",
        "title": "one title",
        "description": "one description",
    },
}


class _Guard:
    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        return ModelTicketGuardDecision(admitted=True, guard_path="stand-in")


class _Writer(HandlerCreateTicket):
    def _linear_api_key(self) -> str:
        return "test-credential"


def _report(_description: str) -> ModelRequirementReport:
    return ModelRequirementReport(
        status=EnumRequirementReportStatus.READER_UNAVAILABLE,
        unavailable_reason="stand-in",
    )


def _name(query: str) -> str:
    found = re.search(r"(?:query|mutation)\s+(\w+)", query)
    return found.group(1) if found else query


class CallerSystem(TicketSystem):
    """The ticket system, with the answers a create asks for."""

    def answer(self, payload: dict[str, object]) -> Answer:
        name = _name(str(payload["query"]))
        data = self._create_data(name)
        if data is None:
            return super().answer(payload)
        self.calls.append(name)
        self.sent.append(payload)
        return (200, {}, {"data": data})

    def _create_data(self, name: str) -> dict[str, Any] | None:
        if name == "GetTeamByName":
            return {"teams": {"nodes": [{"id": "team-1"}]}}
        if name == "GetBacklogState":
            return {"workflowStates": {"nodes": [{"id": "st-backlog"}]}}
        if name == "CreateIssue":
            made = {"identifier": CREATED, "url": f"https://linear.invalid/{CREATED}"}
            return {"issueCreate": {"success": True, "issue": made}}
        if "Label" in name:
            return {"issueLabels": {"nodes": [{"id": "label-1"}]}}
        if "Project" in name:
            return {"issue": {"id": "uuid-issue-2", "project": None}}
        return None


def record(monkeypatch: pytest.MonkeyPatch, kind: str) -> dict[str, Any]:
    """``{"answer": ..., "calls": [...]}`` of the one request of ``kind``."""
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER_NAME)
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    monkeypatch.delenv("ONEX_LANE", raising=False)
    system = CallerSystem(monkeypatch)
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda lane: _Writer(
            ticket_guard=_Guard(),
            read_copies=TicketReadCopies(),
            lane_id=lane,
            requirement_reporter=_report,
        )
    )
    command = ModelTicketWriteRequest.model_validate(
        {
            **REQUESTS[kind],
            "correlation_id": UUID(int=1),
            "idempotency_key": "k-1",
            "requested_by_lane": "lane-a",
        }
    )

    async def _send() -> Any:
        return await effect.handle(command)

    answer = asyncio.run(_send())
    calls = [
        [_name(str(sent["query"])), sent.get("variables") or {}] for sent in system.sent
    ]
    seen = {"answer": answer.model_dump(mode="json"), "calls": calls}
    return dict(json.loads(json.dumps(seen)))
