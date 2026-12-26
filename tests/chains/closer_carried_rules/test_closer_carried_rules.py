# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The carried closer rules end to end: the ticket read, the PR readings, the decision (OMN-28270).

One case per missing fact: each is a hold, never a default that allows.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.dod_closeout_sweep import ModelDodCloseoutDecisionRequest
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelTicketStateTransition,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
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
    TICKET,
    _runtime_proof,
)

pytestmark = pytest.mark.unit

__all__ = ["_runtime_proof"]

REPO = "OmniNode-ai/omnimarket"
CLOSER = "closer-actor"
WATCHER: dict[str, Any] = {"prs": {}}
SUBJECTS = {"omnimarket": ["fix: the work (#7)"]}


class Linear:
    """The reads the ticket write node makes; a name in ``broken`` fails that read."""

    def __init__(self, broken: tuple[str, ...], reopened: bool) -> None:
        self.broken = broken
        self.reopened = reopened

    def _check(self, name: str) -> None:
        if name in self.broken:
            raise LookupError(name)

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        self._check("ticket")
        return SimpleNamespace(
            identifier=issue_id,
            title="t",
            description=f"Landed in {REPO}#7",
            state="In Review",
            assignee="",
            url="",
        )

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds

    def read_chain(self, ticket_id: str) -> tuple[str, str, str]:
        return ("", "", "")

    def read_relations(self, ticket_id: str) -> tuple[list[Any], list[str]]:
        self._check("relations")
        return ([], [])

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        self._check("history")
        if not self.reopened:
            return []
        moves = [("started", "completed", CLOSER), ("completed", "started", "person")]
        return [
            ModelTicketStateTransition(
                from_state=a,
                from_type=a,
                to_state=b,
                to_type=b,
                at=datetime(2026, 12, day, tzinfo=UTC),
                actor_id=actor,
            )
            for day, (a, b, actor) in enumerate(moves, start=1)
        ]

    def viewer_id(self) -> str:
        self._check("writer")
        return CLOSER


def read(broken: tuple[str, ...], reopened: bool) -> Any:
    linear = Linear(broken, reopened)
    effect = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: HandlerCreateTicket(
            linear_client=linear, tracker=linear
        )
    )
    request = ModelTicketWriteRequest(
        operation=EnumTicketOperation.READ,
        ticket_id=TICKET,
        correlation_id=uuid4(),
        idempotency_key="read",
        requested_by_lane="closer",
    )
    return asyncio.run(effect.handle(request))


def assemble(result: Any, **elsewhere: Any) -> dict[str, Any] | None:
    try:
        from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
            guard_facts_from_read,
        )
        from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
            pr_states,
        )
    except ImportError:
        return None  # before the rules existed nothing assembled the facts
    if result is None:
        return None
    return guard_facts_from_read(
        result,
        excluded_ticket_ids=elsewhere["excluded"],
        pull_requests=pr_states(elsewhere["watcher"], elsewhere["subjects"]),
    ).model_dump(mode="json")


def decide(
    *,
    broken: tuple[str, ...] = (),
    reopened: bool = False,
    excluded: tuple[str, ...] | None = (),
    watcher: dict[str, Any] | None = WATCHER,
    subjects: dict[str, list[str]] = SUBJECTS,
) -> Any:
    terminal = read(broken, reopened)
    facts = assemble(
        getattr(terminal, "result", None),
        excluded=excluded,
        watcher=watcher,
        subjects=subjects,
    )
    payload: dict[str, Any] = {
        "kind": "flip_decision",
        "date": DATE,
        "ticket_id": TICKET,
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


def test_control_every_fact_read_closes_the_ticket() -> None:
    result = decide()
    assert str(result.action) == "flipped-done", result.unmet


@pytest.mark.parametrize(
    ("missing", "code"),
    [
        ({"excluded": None}, "exclusion:unread"),
        ({"broken": ("ticket",)}, "exclusion:unread"),
        ({"broken": ("relations",)}, "children:unread"),
        ({"broken": ("relations",)}, "cited-prs:unread"),
        ({"watcher": None}, "cited-prs:unread"),
        ({"subjects": {}}, "cited-prs:unread"),
        ({"broken": ("history",)}, "history:unread"),
        ({"broken": ("writer",), "reopened": True}, "history:closer-unread"),
        ({"reopened": True}, "reopened:verdict-unread"),
    ],
)
def test_a_missing_fact_holds(missing: dict[str, Any], code: str) -> None:
    result = decide(**missing)
    assert str(result.action) == "held-gap", f"let through: {result.action}"
    assert code in result.unmet, result.unmet
