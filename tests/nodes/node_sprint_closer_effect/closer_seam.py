# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's production sources over the real ticket write node: the only fakes are Linear and dod_verify's run."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import ModelTicketStateTransition
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearTicketNode,
    LiveSprintCloserSources,
    map_dod_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserLimits,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_create_ticket.test_compact_result import _Handler, _Tracker

RECORDED = (
    Path(__file__).parents[2]
    / "fixtures"
    / "sprint_closer"
    / "recorded_wrong_closes.json"
)
OWNER = "Owner"
# An owner list for a live run whose tickets are all to stay collaborators' tickets: a live run with no name is refused.
UNASSIGNED_OWNER = "An owner no ticket is assigned to"


class AllowingCloseout:
    """A closeout decision that allows every ticket, for cases about what happens around an allowed Done.

    The closer with the real decision node behind it is driven by ``closeout_seam``.
    """

    def ask(self, **_facts: object) -> Any:
        # Imported here: the seam's other users must load at a base that has no ruling model.
        from omnimarket.nodes.node_sprint_closer_effect.models import (
            ModelCloseoutRuling,
        )

        return ModelCloseoutRuling(may_close=True)

    def record(self, ticket_id: str, verdict: object) -> None:
        return None


def recorded(ticket_id: str) -> dict[str, Any]:
    return cast(
        dict[str, Any], json.loads(RECORDED.read_text(encoding="utf-8"))[ticket_id]
    )


class Linear(_Tracker):
    """One ticket in Linear. ``refuse`` rejects the state change; ``ignore`` accepts it and changes nothing.

    As in Linear, a state change that is applied leaves one entry in the ticket's history.
    """

    def __init__(
        self,
        description: str,
        *,
        assignee: str = OWNER,
        refuse: bool = False,
        ignore: bool = False,
    ) -> None:
        super().__init__(assignee=assignee, description=description)
        self.state = "In Review"
        self.refuse = refuse
        self.ignore = ignore
        self.writes: list[str] = []
        self.history: list[ModelTicketStateTransition] = []

    def _issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            **{**super()._issue(issue_id).__dict__, "state": self.state}
        )

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        if self.refuse:
            self.writes.append("refused")
            raise DoneWriteRefusedError(
                issue_id,
                cast(Any, SimpleNamespace(reason="no receipt for this ticket")),
            )
        self.writes.append("transition")
        answered = self._issue(issue_id).__dict__
        if not self.ignore:
            self.history.append(
                ModelTicketStateTransition(
                    from_state=self.state,
                    from_type="started",
                    to_state="Done",
                    to_type="completed",
                    at=datetime.now(UTC),
                )
            )
            self.state = "Done"
        return SimpleNamespace(**{**answered, "state": "Done"})

    async def add_comment(self, issue_id: str, body: str) -> SimpleNamespace:
        self.writes.append("comment")
        return await super().add_comment(issue_id, body)


class Dod:
    """A dod_verify reading as the sources map it from the verifier's state document."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    def run(self, ticket_id: str, deadline: float | None = None) -> Any:
        return map_dod_checks(self.state)


def approval_of(*tickets: str) -> Any:
    """A stored approval that names ``tickets``, as the closer's reader answers it."""
    # Imported here, as the ruling model above: the seam loads at a base that has no approval.
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelLiveApprovalReading,
    )

    return lambda: ModelLiveApprovalReading(approved_ticket_ids=tickets)


# What the seam's stand-ins answer as the judged evidence of a ticket.
JUDGED = {
    "issue_id": "uuid-seam",
    "state_id": "st-review",
    "assignee_id": None,
    "updated_at": "2026-12-01T00:00:00.000Z",
}


class JudgedAnswers(HandlerCreateTicket):
    """The ticket node over an injected tracker, which answers no wire query.

    It answers the judging read with ``JUDGED`` and takes a Done that carries exactly that
    to the in-memory write. The guarded write itself runs over the wire stand-in in
    ``tests/nodes/node_create_ticket`` and ``test_judged_evidence_sent``.
    """

    def _read(self, request: Any) -> Any:
        result = super()._read(request)
        if not getattr(request, "judging", False):
            return result
        from omnimarket.models.model_guarded_done import ModelExpectedTicket

        return result.model_copy(
            update={"judged": ModelExpectedTicket.model_validate(JUDGED)}
        )

    def _transition_guarded(self, request: Any, expected: Any, guard_path: str) -> Any:
        assert expected.model_dump() == JUDGED
        return self._transition(request.model_copy(update={"expected": None}))


class _JudgedHandler(JudgedAnswers, _Handler):
    pass


def linear_client(
    tracker: Linear,
    state_dir: Path,
    *,
    node: HandlerLinearTicketWriteEffect | None = None,
    approved: tuple[str, ...] | None = None,
) -> LinearTicketNode:
    """The closer's Linear client over the write node's own handler and terminal models."""
    node = node or HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _JudgedHandler(tracker)
    )
    topics = load_ticket_topics()

    def call(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        answer = asyncio.run(node.handle(request))
        payload = answer.model_dump(mode="json")
        failed = payload["outcome"] != "completed"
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

    bus_call = BusTicketCall(call=call)
    if approved is not None:
        bus_call.approval = approval_of(*approved)
    return LinearTicketNode(bus_call, state_dir)


def run_closer(
    tracker: Linear, state: dict[str, Any], state_dir: Path, ticket_id: str = "OMN-1"
) -> ModelTicketOutcome:
    sources = LiveSprintCloserSources(
        linear=linear_client(tracker, state_dir, approved=(ticket_id,)),
        dod=cast(Any, Dod(state)),
        closeout=AllowingCloseout(),
    )
    plan = ModelSprintCloserPlan.model_validate(
        {
            "owner_assignees": (OWNER,),
            "actor": "test (none)",
            "dry_run": False,
            "trigger": "test",
        }
    )
    # The write node changes a ticket assigned to someone only where that assignee is admitted by its setting.
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER)
        return sources.run_ticket(plan, ticket_id)


def passing(
    command: str = "uv run pytest tests/test_one.py -q",
) -> dict[str, Any]:
    """A dod_verify state document whose one check passed, ran ``command`` and binds AC1."""
    return {
        "contract_repository": "OmniNode-ai/omnimarket",
        "contract_commit_sha": "0123456789abcdef",
        "contract_repo_path": "contracts/OMN-1.yaml",
        "checks": [
            {
                "evidence_id": "c1",
                "status": "verified",
                "binds_ac": ["AC1"],
                "proof_class": "behavior",
                "test_commands": [command],
            }
        ],
    }


def one_criterion(
    falsifier: str = "uv run pytest tests/test_one.py -q",
) -> str:
    return f"## Acceptance criteria\n\n- [ ] AC1: one -- falsifier: {falsifier}\n"


def stored_limits(
    timeout: int = 5000, interval: float = 0.2
) -> Callable[[], ModelSprintCloserLimits]:
    """What the settings store holds for the closer's ticket reads, as a test states it.

    The long default suits tests that move the server's clock during a read, which no real heartbeat keeps up with.
    """
    limits = ModelSprintCloserLimits(
        activity_heartbeat_timeout_seconds=timeout,
        activity_heartbeat_interval_seconds=interval,
    )
    return lambda: limits
