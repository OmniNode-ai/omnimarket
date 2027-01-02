# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Record legacy ticket requests, their answers and the complete tracker queries.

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
from tests.nodes.node_create_ticket.linear_wire_fake import use_store

ORIGINAL = "- [ ] AC1: Original"
CREATED = "OMN-91002"

# All ticket CLI operations plus failure, retry and overlap without ``expected``.
REQUESTS: dict[str, dict[str, Any]] = {
    "read": {"operation": "read", "ticket_id": TICKET},
    "read_batch": {"operation": "read_batch", "ticket_ids": [TICKET]},
    "read_first_text": {"operation": "read_first_text", "ticket_ids": [TICKET]},
    "search": {"operation": "search", "query": "title", "limit": 2},
    "list_comments": {"operation": "list_comments", "since": "2026-11-30T00:00:00Z"},
    "append_criteria": {
        "operation": "append_criteria",
        "ticket_id": TICKET,
        "criterion_label": "AC2",
        "criterion_line": "- [ ] AC2: Another",
    },
    "replace_criterion": {
        "operation": "replace_criterion",
        "ticket_id": TICKET,
        "criterion_line": ORIGINAL,
        "replacement_line": "- [ ] AC1: Revised",
    },
    "remove_criterion": {
        "operation": "remove_criterion",
        "ticket_id": TICKET,
        "criterion_line": ORIGINAL,
    },
    "failure": {
        "operation": "remove_criterion",
        "ticket_id": TICKET,
        "criterion_line": "- [ ] AC7: Missing",
    },
    "retry": {"operation": "comment", "ticket_id": TICKET, "body": "retry once"},
    "overlap": {"operation": "transition", "ticket_id": TICKET, "state": "Done"},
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
    """Serve additional tracker reads and retain criterion edits for readback."""

    description = "body"

    def issue_record(self) -> dict[str, Any]:
        return {**super().issue_record(), "description": self.description}

    def data_of(self, name: str, variables: dict[str, Any]) -> dict[str, Any]:
        if name == "UpdateIssue" and "description" in variables["input"]:
            self.description = variables["input"]["description"]
            return {"issueUpdate": {"success": True, "issue": self.issue_record()}}
        return super().data_of(name, variables)

    def answer(self, payload: dict[str, object]) -> Answer:
        name = _name(str(payload["query"]))
        data = self._create_data(name)
        if data is None:
            return super().answer(payload)
        self.calls.append(name)
        self.sent.append(payload)
        return (200, {}, {"data": data})

    def _create_data(self, name: str) -> dict[str, Any] | None:
        if name == "SearchIssues":
            return {"searchIssues": {"nodes": [self.issue_record()]}}
        if name == "CommentsSince":
            comment = {
                "id": "c-1",
                "issue": {"identifier": TICKET},
                "body": "note",
                "createdAt": "2026-12-01T00:00:00Z",
            }
            return {
                "comments": {"nodes": [comment], "pageInfo": {"hasNextPage": False}}
            }
        if "documentContentHistory(" in name:
            text = {"type": "text", "text": "Original"}
            doc = {"type": "doc", "content": [{"type": "paragraph", "content": [text]}]}
            entry = {
                "contentDataSnapshotAt": self.issue_record()["createdAt"],
                "contentData": doc,
            }
            return {"documentContentHistory": {"history": [entry]}}
        if "documentContent {" in name:
            return {
                "issue": {**self.issue_record(), "documentContent": {"id": "doc-1"}}
            }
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
    """Record ordered answers and tracker calls for one scenario."""
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER_NAME)
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    monkeypatch.delenv("ONEX_LANE", raising=False)
    use_store(monkeypatch, None)
    system = CallerSystem(monkeypatch)
    if kind in {"append_criteria", "replace_criterion", "remove_criterion", "failure"}:
        system.description = f"## Acceptance Criteria\n{ORIGINAL}\n"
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
        if kind == "retry":
            first = await effect.handle(command)
            second = await effect.handle(
                command.model_copy(update={"correlation_id": UUID(int=2)})
            )
            return [first, second]
        if kind == "overlap":
            other = command.model_copy(
                update={
                    "correlation_id": UUID(int=2),
                    "idempotency_key": "k-2",
                    "requested_by_lane": "lane-b",
                }
            )
            # Both callers enter handle before the first scheduled write runs.
            return await asyncio.gather(effect.handle(command), effect.handle(other))
        return [await effect.handle(command)]

    answer = asyncio.run(_send())
    calls = [
        {
            "query": " ".join(str(sent["query"]).split()),
            "variables": sent.get("variables") or {},
        }
        for sent in system.sent
    ]
    seen = {"answer": [item.model_dump(mode="json") for item in answer], "calls": calls}
    return dict(json.loads(json.dumps(seen)))
