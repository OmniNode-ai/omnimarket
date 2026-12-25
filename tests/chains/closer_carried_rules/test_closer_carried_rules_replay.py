# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay recorded real tickets through the kept path and the retired closer's guards (OMN-28270).

``replay_tickets.json`` holds what the ticket read and the PR readings returned for each
ticket: ids, state types, PR references, times and anonymized actors. No verifier ran:
every ticket is given a passing verdict, so only the guards decide, which is the hardest
case for "no ticket is proposed Done that the retired closer would hold". Writes go to
an in-memory tracker that records them; nothing is sent.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.nodes.node_evidence_autoclose_sweep_effect.handlers import (
    handler_evidence_autoclose_sweep as retired,
)

from omnimarket.models.dod_closeout_sweep import ModelDodCloseoutDecisionRequest
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
    ModelTicketStateTransition,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    ModelTicketGuardDecision,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_dod_closeout_sweep_compute.test_closer_carried_rules_dod_closeout_sweep_compute import (
    COUNTS,
    DATE,
    PROOF,
    _runtime_proof,
)

pytestmark = pytest.mark.unit

__all__ = ["_runtime_proof"]

TICKETS: list[dict[str, Any]] = json.loads(
    Path(__file__).with_name("replay_tickets.json").read_text()
)["tickets"]


def description_of(ticket: dict[str, Any]) -> str:
    lines = [
        f"PR #{number}" if repo is None else f"{repo}#{number}"
        for repo, number in ticket["cites"]
    ]
    return "\n".join(lines)


def read_of(ticket: dict[str, Any]) -> ModelCreateTicketResult:
    from omnimarket.models.model_ticket_io import ModelTicketChild

    children = ticket["children"]
    return ModelCreateTicketResult(
        status="read",
        operation=EnumTicketOperation.READ,
        ticket_id=ticket["ticket_id"],
        team="Omninode",
        description_body=description_of(ticket),
        attachment_urls=[],
        relations_read=children is not None,
        children=None
        if children is None
        else [ModelTicketChild(ticket_id=c, state_type=s) for c, s in children],
        writer_id="closer" if ticket["writer_read"] else "",
        state_history_read=ticket["history"] is not None,
        state_history=None
        if ticket["history"] is None
        else [
            ModelTicketStateTransition(
                at=datetime.fromisoformat(at),
                from_state=from_state,
                from_type=from_type,
                to_state=to_state,
                to_type=to_type,
                actor_id=actor,
            )
            for at, from_state, from_type, to_state, to_type, actor in ticket["history"]
        ],
    )


def assemble(ticket: dict[str, Any], excluded: tuple[str, ...]) -> dict[str, Any]:
    from omnimarket.models.closer_guard_facts import ModelCloserPrState
    from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
        guard_facts_from_read,
    )

    return guard_facts_from_read(
        read_of(ticket),
        excluded_ticket_ids=excluded,
        pull_requests=tuple(
            ModelCloserPrState(repo=r, number=n, state=s, merged_at=m)
            for r, n, s, m in ticket["pull_requests"]
        ),
    ).model_dump(mode="json")


def kept(ticket: dict[str, Any], excluded: tuple[str, ...]) -> Any:
    try:
        facts = assemble(ticket, excluded)
    except (ImportError, ValueError):
        facts = None  # before the rules nothing assembled the facts
    payload: dict[str, Any] = {
        "kind": "flip_decision",
        "date": DATE,
        "ticket_id": ticket["ticket_id"],
        "all_prs_merged": True,
        "criteria": ["AC1"],
        "bound_criteria": ["AC1"],
        **COUNTS,
        "runtime_proof": dict(PROOF),
        "guard_facts": facts,
    }
    known = ModelDodCloseoutDecisionRequest.model_fields
    return HandlerDodCloseoutSweep().handle(
        ModelDodCloseoutDecisionRequest.model_validate(
            {k: v for k, v in payload.items() if k in known}
        )
    )


def retired_holds(ticket: dict[str, Any], excluded: tuple[str, ...]) -> list[str]:
    """The retired closer's own guard functions over the same facts."""
    holds: list[str] = []
    fence = retired._excluded_tickets(SimpleNamespace(exclude_tickets=list(excluded)))
    if ticket["ticket_id"] in fence:
        holds.append("excluded")
    children = ticket["children"]
    still_open = retired._open_children(
        {
            "children": None
            if children is None
            else {
                "nodes": [{"identifier": c, "state": {"type": s}} for c, s in children]
            }
        }
    )
    if still_open is None:
        holds.append("children-unread")
    elif still_open:
        holds.append("open-children")
    refs = retired._cited_product_pr_refs(description_of(ticket), ())
    states = {
        (r.rsplit("/", 1)[-1].lower(), n): s for r, n, s, _ in ticket["pull_requests"]
    }
    if len(refs) > 25:
        holds.append("cited-over-limit")
    for repo, number in refs:
        state = (
            "unresolvable"
            if repo is None
            else states.get((repo.rsplit("/", 1)[-1].lower(), number), "unread")
        )
        if state != "merged":
            holds.append(f"cited-{state}")
    history = [
        {
            "id": str(index),
            "createdAt": at.replace("+00:00", "Z"),
            "actorId": actor or None,
            "fromState": {"type": from_type},
            "toState": {"type": to_type},
        }
        for index, (at, _, from_type, _, to_type, actor) in enumerate(
            ticket["history"] or []
        )
    ]
    closer_done = False
    closer_reverted = bool(retired._closer_flip_was_reverted(history))
    for _, _, was, _, now, actor in sorted(
        ticket["history"] or [], key=lambda h: str(h[0])
    ):
        if now == "completed" and was != "completed":
            closer_done = actor in ("", "closer")
        elif was == "completed" and now != "completed" and closer_done:
            closer_reverted = True
    if ticket["history"] is None:
        holds.append("history-unread")
    elif closer_reverted:
        merged = tuple(
            (f"{r}#{n}", m) for r, n, s, m in ticket["pull_requests"] if s == "merged"
        )
        after, unread = retired._evidence_after_revert(
            retired._newest_revert_entry_created_at(history), merged
        )
        if unread or not after:
            holds.append("reverted-close")
    return sorted(set(holds))


class Recorder:
    """The ticket as recorded; writes are kept here and sent nowhere."""

    def __init__(self, ticket: dict[str, Any], history_records: bool) -> None:
        self.state = str(ticket["state"])
        self.history = [
            ModelTicketStateTransition(
                from_state=from_state,
                from_type=from_type,
                to_state=to_state,
                to_type=to_type,
                at=datetime.fromisoformat(at),
            )
            for at, from_state, from_type, to_state, to_type, _ in ticket["history"]
            or []
        ]
        self.history_records = history_records
        self.writes: list[str] = []

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id, description="", assignee="", state=self.state, url=""
        )

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        to = updates["stateId"].removeprefix("id:")
        self.writes.append(to)
        if self.history_records:
            self.history.append(
                ModelTicketStateTransition(
                    from_state=self.state,
                    from_type="started",
                    to_state=to,
                    to_type="completed",
                    at=datetime.fromisoformat("2027-01-01T00:00:00+00:00"),
                )
            )
        self.state = to
        return await self.get_issue(issue_id)

    async def add_comment(self, issue_id: str, body: str) -> Any:
        self.writes.append("comment")

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds

    def resolve_state_id(self, ticket_id: str, state: str) -> str:
        return f"id:{state}"

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        return list(self.history)

    def create_ticket(self, **_: Any) -> Any:
        raise AssertionError("a transition never creates")


class Guard:
    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        return ModelTicketGuardDecision(admitted=True, reason="", guard_path="/g")


def write_done(ticket: dict[str, Any], *, history_records: bool) -> tuple[str, Any]:
    board = Recorder(ticket, history_records)
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: HandlerCreateTicket(
            linear_client=board,
            tracker=board,
            state_resolver=board,
            ticket_guard=Guard(),
        )
    )
    # The field is newer than the merge base, where this replay must still run.
    no_wait: dict[str, Any] = (
        {"readback_delay_s": 0.0}
        if "readback_delay_s" in ModelTicketWriteRequest.model_fields
        else {}
    )
    result = asyncio.run(
        effect.handle(
            ModelTicketWriteRequest(
                operation=EnumTicketOperation.TRANSITION,
                ticket_id=ticket["ticket_id"],
                state="Done",
                correlation_id=uuid4(),
                idempotency_key=str(uuid4()),
                requested_by_lane="closer",
                **no_wait,
            )
        )
    )
    said = (
        result.result.status
        if isinstance(result, ModelTicketWriteCompleted)
        else result.reason
    )
    return str(said), board.writes


def test_replay_proposes_no_done_the_retired_closer_would_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    # One ticket that would otherwise close stands for the exclusion list.
    fenced = next(
        t["ticket_id"]
        for t in TICKETS
        if t["state"] != "Done" and str(kept(t, ()).action) == "flipped-done"
    )
    codes: set[str] = set()
    wrong: list[str] = []
    differences: list[str] = []
    proposed: list[dict[str, Any]] = []
    for ticket in TICKETS:
        result = kept(ticket, (fenced,))
        flips = str(result.action) == "flipped-done"
        held_by_retired = retired_holds(ticket, (fenced,))
        unmet = [u for u in (result.unmet or []) if ":" in u]
        codes.update(unmet)
        written = ""
        if flips:
            proposed.append(ticket)
            written, writes = write_done(ticket, history_records=True)
            written = f"{written} writes={writes}"
        line = (
            f"{ticket['ticket_id']} kept={result.action} {unmet} "
            f"retired={held_by_retired} {written}"
        )
        print("REPLAY", line)
        if flips and held_by_retired:
            wrong.append(line)
        if flips == bool(held_by_retired):
            differences.append(line)
    unconfirmed = next(t for t in proposed if t["state"] != "Done")
    said, writes = write_done(unconfirmed, history_records=False)
    codes.add(said)
    print("REPLAY unconfirmed-write", unconfirmed["ticket_id"], said, writes)
    print(
        "REPLAY total",
        len(TICKETS),
        "kept-done",
        len(proposed),
        "differences",
        len(differences),
        "kept-done-retired-holds",
        len(wrong),
        "codes",
        sorted(codes),
    )
    assert len(TICKETS) >= 30
    assert not wrong, wrong
    assert codes >= {
        "exclusion:listed",
        "children:open",
        "children:unread",
        "cited-prs:open",
        "cited-prs:closed-unmerged",
        "cited-prs:unread",
        "reopened:verdict-unread",
        "done_unconfirmed_restored",
    }, codes
