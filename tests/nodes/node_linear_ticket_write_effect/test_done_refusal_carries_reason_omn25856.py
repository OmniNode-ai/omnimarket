# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC35: a refused Done write names its cause where a closer reads it."""

from __future__ import annotations

import logging
from typing import cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.ticket.model_done_write_decision import (
    ModelDoneWriteDecision,
)
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError
from pydantic import JsonValue

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_linear_ticket_write_effect.handlers import (
    handler_linear_ticket_write as writer,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import approval_of

pytestmark = pytest.mark.unit

_TICKET = "OMN-1"
_CAUSE = "dod_verify reached no output for OMN-1 (exit_code=-1): Timeout"


class _Refusing:
    def __init__(self, reason: str) -> None:
        self.reason = reason

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        raise DoneWriteRefusedError(
            _TICKET, ModelDoneWriteDecision(allowed=False, reason=self.reason)
        )


def _done_request(correlation_id: UUID) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest(
        correlation_id=correlation_id,
        operation=EnumTicketOperation.TRANSITION,
        idempotency_key="k",
        requested_by_lane="lane-a",
        team="Omninode",
        ticket_id=_TICKET,
        state="Done",
    )


async def _logged(reason: str, caplog: pytest.LogCaptureFixture) -> tuple[str, UUID]:
    handler = writer.HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _Refusing(reason)
    )
    correlation_id = uuid4()
    with caplog.at_level(logging.WARNING, logger=writer.__name__):
        await handler.handle(_done_request(correlation_id))
    (line,) = [
        record.getMessage()
        for record in caplog.records
        if "done write refused" in record.getMessage()
    ]
    return line, correlation_id


async def test_the_writer_log_names_ticket_correlation_lane_and_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line, correlation_id = await _logged(_CAUSE, caplog)
    assert _TICKET in line
    assert str(correlation_id) in line
    assert "lane-a" in line
    assert _CAUSE in line


async def test_the_writer_log_is_one_bounded_line_without_a_credential(
    caplog: pytest.LogCaptureFixture,
) -> None:
    planted = "ghp_" + "a1" * 18
    line, _ = await _logged(f"first {planted} " + "x" * 2000 + "\nsecond line", caplog)
    assert planted not in line
    assert "second line" not in line
    assert "\n" not in line
    assert len(line) < 700


async def test_a_verifier_stopped_by_the_writers_wait_says_how_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def timed_out(
        ticket_id: str, cwd: str, timeout: float, **_: object
    ) -> tuple[None, int, str]:
        return None, -1, f"Timeout running dod_verify for {ticket_id}"

    monkeypatch.setattr(writer, "run_dod_verify_command", timed_out)
    guard = writer._done_write_guard()
    decision = await guard.decide(ticket_id=_TICKET, description="d")
    assert not decision.allowed
    assert "Timeout running dod_verify for OMN-1 after " in decision.reason
    assert " s, no verdict read" in decision.reason


async def test_a_verifier_failure_that_is_no_timeout_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(
        ticket_id: str, cwd: str, timeout: float, **_: object
    ) -> tuple[None, int, str]:
        return None, 2, "no such node"

    monkeypatch.setattr(writer, "run_dod_verify_command", broken)
    decision = await writer._done_write_guard().decide(
        ticket_id=_TICKET, description="d"
    )
    assert decision.reason.endswith("(exit_code=2): no such node")


def test_the_sprint_closers_error_carries_the_cause() -> None:
    def refused(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=uuid4(),
                command_topic="c",
                command_envelope_id=uuid4(),
                terminal_topic="t",
            ),
            failed=True,
            payload=cast(
                "dict[str, JsonValue]",
                {
                    "outcome": "failed",
                    "reason": "done_write_refused",
                    "finding_codes": ["done_write_gate_refused"],
                    "terminal_failure_cause": _CAUSE,
                },
            ),
        )

    with pytest.raises(RuntimeError) as raised:
        BusTicketCall(call=refused, approval=approval_of(_TICKET))(
            {
                "operation": "transition",
                "ticket_id": _TICKET,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    assert "done_write_refused" in str(raised.value)
    assert _CAUSE in str(raised.value)
