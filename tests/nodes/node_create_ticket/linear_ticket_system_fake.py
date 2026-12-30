# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One ticket system in memory behind the wire stand-in of ``linear_wire_fake``.

It holds one issue, answers every call of a state move from that record, counts mutations
and comments, and can change the record or spoil the answer at any one call.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tests.nodes.node_create_ticket.linear_wire_fake import Linear

TICKET = "OMN-91001"
ISSUE_ID = "uuid-issue-1"
WRITER_ID = "user-writer"
OWNER_ID = "user-owner"
OWNER_NAME = "owner name"
UPDATED_AT = "2026-12-01T00:00:00.000Z"

STATES: dict[str, dict[str, str]] = {
    "st-review": {"id": "st-review", "name": "In Review", "type": "started"},
    "st-paused": {"id": "st-paused", "name": "Paused", "type": "started"},
    "st-done": {"id": "st-done", "name": "Done", "type": "completed"},
}

Answer = tuple[int, dict[str, str], Any]
Spoil = Callable[[Answer], Answer]


class TicketSystem(Linear):
    """``calls`` names every request by its GraphQL operation, in the order sent."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.calls: list[str] = []
        # The requests and the receipt gate's runs, in the order they happened.
        self.trace: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.mutations: list[dict[str, Any]] = []
        self.comments: list[str] = []
        self.state_id = "st-review"
        self.owner: tuple[str, str] | None = (OWNER_ID, OWNER_NAME)
        self.states = copy.deepcopy(STATES)
        self._entry = 0
        self.history: list[dict[str, Any]] = [
            self.move("st-paused", "st-review", OWNER_ID, "2026-12-01T00:00:00Z")
        ]
        self.history_page_size = 100
        self.records_history = True
        self.commits = True
        self.before: dict[tuple[str, int], Callable[[], None]] = {}
        self.spoil: dict[tuple[str, int], Spoil] = {}
        # Spoils the next request, whatever its name.
        self.next_spoil: Spoil | None = None
        self.gate_runs = 0
        self.during_gate: Callable[[], None] | None = None
        self.gate_refusal: Exception | None = None
        self._minute = 0
        # The ticket's time of last change; every change to the record moves it.
        self.updated_at = UPDATED_AT
        self._changes = 0

        async def _enforce(_guard: object, **_kwargs: object) -> None:
            self.gate_runs += 1
            self.trace.append("gate")
            if self.during_gate is not None:
                self.during_gate()
            if self.gate_refusal is not None:
                raise self.gate_refusal

        monkeypatch.setattr(
            "omnibase_infra.handlers.done_write_receipt_guard."
            "DoneWriteReceiptGuard.enforce",
            _enforce,
        )

    # -- the record ----------------------------------------------------------
    def move(self, source: str, target: str, actor: str, at: str) -> dict[str, Any]:
        self._entry += 1
        return {
            "id": f"h-{self._entry}",
            "createdAt": at,
            "actor": {"id": actor},
            "fromState": dict(self.states[source]),
            "toState": dict(self.states[target]),
        }

    def touch(self) -> None:
        self._changes += 1
        self.updated_at = f"2026-12-24T21:00:00.{self._changes:03d}Z"

    def person_moves(
        self, target: str, *, actor: str = "user-person", at: str = ""
    ) -> None:
        self._minute += 1
        stamp = at or f"2026-12-24T20:{self._minute:02d}:00Z"
        self.history.append(self.move(self.state_id, target, actor, stamp))
        self.state_id = target
        self.touch()

    def reassign(self, owner: tuple[str, str] | None) -> None:
        self.owner = owner
        self.touch()

    def issue_record(self) -> dict[str, Any]:
        state = dict(self.states[self.state_id])
        owner = (
            None if self.owner is None else {"id": self.owner[0], "name": self.owner[1]}
        )
        return {
            "id": ISSUE_ID,
            "identifier": TICKET,
            "title": "title",
            "description": "body",
            "url": f"https://linear.invalid/{TICKET}",
            "state": state,
            "assignee": owner,
            "parent": None,
            "project": None,
            "createdAt": "2026-12-01T00:00:00Z",
            "updatedAt": self.updated_at,
            "children": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            "attachments": {"pageInfo": {"hasNextPage": False}, "nodes": []},
        }

    def history_of(self, after: str | None) -> dict[str, Any]:
        start = int(after) if after and after.isdigit() else 0
        end = start + self.history_page_size
        more = end < len(self.history)
        return {
            "pageInfo": {"hasNextPage": more, "endCursor": str(end) if more else None},
            "nodes": copy.deepcopy(self.history[start:end]),
        }

    # -- the wire ------------------------------------------------------------
    def answer(self, payload: dict[str, object]) -> Answer:
        query = str(payload["query"])
        found = re.search(r"(?:query|mutation)\s+(\w+)", query)
        assert found, query
        name = found.group(1)
        self.calls.append(name)
        self.trace.append(name)
        self.sent.append(payload)
        self.requests.append(payload)
        nth = self.calls.count(name)
        action = self.before.get((name, nth))
        if action is not None:
            action()
        variables = payload.get("variables") or {}
        assert isinstance(variables, dict)
        answer: Answer = (200, {}, {"data": self.data_of(name, variables)})
        spoil = self.next_spoil or self.spoil.get((name, nth))
        self.next_spoil = None
        return spoil(answer) if spoil is not None else answer

    def data_of(self, name: str, variables: dict[str, Any]) -> dict[str, Any]:
        record = self.issue_record()
        after = variables.get("after")
        if name in ("GetIssue", "GetTicketSnapshot"):
            record["history"] = self.history_of(after)
            return {"viewer": {"id": WRITER_ID}, "issue": record}
        if name in ("GetIssueStateHistory", "GetGuardedStateHistory"):
            return {"issue": {"id": ISSUE_ID, "history": self.history_of(after)}}
        if name in ("GetIssueTeamState", "GetGuardedTargetState"):
            nodes = [
                dict(s) for s in self.states.values() if s["name"] == variables["name"]
            ]
            states = {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
            return {"issue": {"id": ISSUE_ID, "team": {"states": states}}}
        if name == "GetGuardedLastRead":
            wanted = str(variables["name"]).casefold()
            nodes = [
                dict(s) for s in self.states.values() if s["name"].casefold() == wanted
            ]
            record["team"] = {
                "states": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
            }
            return {"viewer": {"id": WRITER_ID}, "issue": record}
        if name == "GetWorkflowState":
            return {"workflowState": dict(self.states[variables["id"]])}
        if name == "UpdateIssue":
            self.mutations.append(dict(variables))
            if self.commits:
                target = variables["input"]["stateId"]
                if self.records_history:
                    self.person_moves(target, actor=WRITER_ID)
                else:
                    self.state_id = target
                    self.touch()
            return {"issueUpdate": {"success": True, "issue": self.issue_record()}}
        if name == "AddComment":
            self.comments.append(str(variables["input"]["body"]))
            comment = {"id": "c-1", "body": "b", "createdAt": "2026-12-24T20:00:00Z"}
            return {"commentCreate": {"success": True, "comment": comment}}
        if name == "GetViewer":
            return {"viewer": {"id": WRITER_ID}}
        raise AssertionError(f"the stand-in has no answer for {name}")


# -- ways to spoil one answer ----------------------------------------------------
def edit(change: Callable[[Any], None]) -> Spoil:
    """Change the answer's body in place."""

    def _spoil(answer: Answer) -> Answer:
        body = json.loads(json.dumps(answer[2]))
        change(body)
        return answer[0], answer[1], body

    return _spoil


def foreign_issue(body: Any) -> None:
    data = body["data"]
    holder = data.get("issueUpdate", data)
    holder["issue"]["id"] = "uuid-issue-2"


def rate_limited(_answer: Answer) -> Answer:
    return 429, {"Retry-After": "1"}, {"errors": [{"extensions": {}}]}


def server_error(_answer: Answer) -> Answer:
    return 500, {}, {"errors": [{"message": "no"}]}


def lost(_answer: Answer) -> Answer:
    raise httpx.ReadError("the answer was lost")
