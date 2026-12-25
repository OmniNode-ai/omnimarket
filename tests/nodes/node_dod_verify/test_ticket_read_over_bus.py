# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21146 -- dod_verify reads the ticket over the bus, with no Linear credential.

The durable gate and the criteria check send ``node_linear_ticket_write_effect``'s
``read`` operation over the event bus. The bus transport is replaced here by one
that answers with that node's own terminal models. No ``LINEAR_API_KEY`` is in
the environment, and an HTTP request or a project tracker is a failure. A ticket
that cannot be read still refuses.
"""

from __future__ import annotations

import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_evidence_github_effect import (
    HandlerDurableEvidenceGateEffect,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    ModelDodVerifyState,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    ticket_bus_call,
)
from tests.test_dod_verify_acceptance_basis import _run
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import criteria_body
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import World, contract
from tests.unit.nodes.node_dod_verify.test_omn_20858_criteria_drift import (
    _pinned_contract,
    _statements,
)

pytestmark = pytest.mark.unit

_REAL_RUN_GATE = EvidenceCollector.run_durable_gate
_DESCRIPTION = (
    "## Acceptance criteria\n\n- [ ] AC1: it works -- falsifier: uv run pytest t.py\n"
)
_UNREAD = ("failed", "silent", "other_ticket", "broken")


@dataclass
class _Bus:
    """The ticket node as seen from the caller: one terminal per request."""

    description: str = _DESCRIPTION
    mode: str = "completed"
    requests: list[ModelTicketWriteRequest] = field(default_factory=list)
    lanes: list[str] = field(default_factory=list)

    def open(self, *, bus_lane: str, **_kwargs: Any) -> Callable[..., Any]:
        self.lanes.append(bus_lane)
        return self.call

    def call(self, request: ModelTicketWriteRequest) -> Any:
        self.requests.append(request)
        if self.mode == "silent":
            raise ticket_bus_call.TicketBusCallError("no answer on lane")
        if self.mode == "broken":
            raise ValueError("secret-bearing transport text")
        identity = {
            "correlation_id": request.correlation_id,
            "operation": request.operation,
            "idempotency_key": request.idempotency_key,
            "requested_by_lane": request.requested_by_lane,
        }
        if self.mode == "failed":
            body = ModelTicketWriteFailed(
                **identity,
                reason="secret_unavailable",
                terminal_failure_cause="secret_unavailable",
                finding_codes=["linear_api_key_unresolved"],
            ).model_dump(mode="json")
            return _Terminal(True, body)
        ticket = "OMN-1" if self.mode == "other_ticket" else str(request.ticket_id)
        body = ModelTicketWriteCompleted(
            **identity,
            result=ModelCreateTicketResult(
                status="read",
                operation=EnumTicketOperation.READ,
                ticket_id=ticket,
                description_body=self.description,
            ),
        ).model_dump(mode="json")
        return _Terminal(False, body)


@dataclass
class _Terminal:
    failed: bool
    payload: dict[str, Any]


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> _Bus:
    """No Linear credential, no direct Linear route, and a ticket node on the bus."""
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)

    def _no_http(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("dod_verify opened its own HTTP connection")

    async def _no_tracker(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("dod_verify built its own project tracker")

    monkeypatch.setattr(urllib.request, "urlopen", _no_http)
    monkeypatch.setattr(
        "omnimarket.nodes.node_dod_verify.services.linear_criteria_tracker.linear_project_tracker",
        _no_tracker,
    )
    fake = _Bus()
    monkeypatch.setattr(ticket_bus_call, "bus_ticket_call", fake.open)
    return fake


def test_the_durable_gate_reads_the_ticket_through_the_ticket_node(bus: _Bus) -> None:
    description, labels, detail = HandlerDurableEvidenceGateEffect.read_ticket(
        "OMN-90401"
    )

    assert (description, labels, detail) == (_DESCRIPTION, frozenset(), "")
    [request] = bus.requests
    assert request.operation is EnumTicketOperation.READ
    assert request.ticket_id == "OMN-90401"
    assert bus.lanes == ["dev"]


@pytest.mark.parametrize("mode", _UNREAD)
def test_the_durable_gate_names_why_a_ticket_is_unread(bus: _Bus, mode: str) -> None:
    bus.mode = mode

    description, labels, detail = HandlerDurableEvidenceGateEffect.read_ticket(
        "OMN-90401"
    )

    assert (description, labels) == ("", frozenset())
    assert detail
    assert "secret-bearing" not in detail
    assert len(bus.requests) == 1


def _verify_merged_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ModelDodVerifyState:
    ticket = "OMN-90402"
    world = World(tmp_path)
    world.merge(
        "omnimarket",
        41,
        f"feat({ticket}): first",
        {f"contracts/{ticket}.yaml": contract(ticket, "dod-bound", ["AC1"])},
    )
    world.install(monkeypatch)
    monkeypatch.setattr(EvidenceCollector, "run_durable_gate", _REAL_RUN_GATE)
    state = HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            ticket_id=ticket,
            execution_audience=EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
        )
    )
    assert isinstance(state, ModelDodVerifyState)
    return state


@pytest.mark.parametrize("mode", _UNREAD)
def test_an_unread_ticket_refuses_a_merged_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: _Bus, mode: str
) -> None:
    bus.mode = mode

    state = _verify_merged_ticket(tmp_path, monkeypatch)

    assert state.status is not EnumDodVerifyStatus.VERIFIED
    [gate] = [
        c for c in state.checks if c.evidence_id == "durable_gate::contract_on_occ_main"
    ]
    assert "ticket unreadable" in (gate.message or "")
    assert bus.requests


def test_the_criteria_check_reads_twice_through_the_ticket_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: _Bus
) -> None:
    bus.description = criteria_body(_statements())

    state = _run(
        tmp_path,
        monkeypatch,
        _pinned_contract(),
        no_ticket_reader=True,
        execution_audience="local_done_gate",
    )

    assert state.status is EnumDodVerifyStatus.VERIFIED
    assert state.criteria_delegated is False
    assert [r.operation for r in bus.requests] == [EnumTicketOperation.READ] * 2


@pytest.mark.parametrize("mode", _UNREAD)
def test_an_unread_ticket_refuses_the_criteria_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: _Bus, mode: str
) -> None:
    bus.mode = mode

    state = _run(
        tmp_path,
        monkeypatch,
        _pinned_contract(),
        no_ticket_reader=True,
        execution_audience="local_done_gate",
    )

    assert state.status is EnumDodVerifyStatus.UNRESOLVED
    assert state.unresolved_cause is EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE
    assert "secret-bearing" not in (state.error_message or "")


def test_the_hosted_audience_still_delegates_and_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: _Bus
) -> None:
    state = _run(tmp_path, monkeypatch, _pinned_contract(), no_ticket_reader=True)

    assert state.criteria_delegated is True
    assert bus.requests == []
