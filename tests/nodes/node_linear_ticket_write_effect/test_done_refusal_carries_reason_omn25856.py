# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC35: a refused Done write names its cause where a closer reads it."""

from __future__ import annotations

import asyncio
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
    # The cause does not name the ticket, so only the log line itself can.
    cause = "dod_verify reached no output (exit_code=-1): Timeout"
    line, correlation_id = await _logged(cause, caplog)
    assert f"ticket={_TICKET} " in line
    assert str(correlation_id) in line
    assert "lane-a" in line
    assert cause in line


async def test_the_writer_log_is_one_bounded_line_without_a_credential(
    caplog: pytest.LogCaptureFixture,
) -> None:
    planted = "ghp_" + "a1" * 18
    line, _ = await _logged(f"first {planted} " + "x" * 2000 + "\nsecond line", caplog)
    assert planted not in line
    assert "second line" not in line
    assert "\n" not in line
    assert len(line) < 700


async def test_the_writer_log_stops_at_the_first_line_of_the_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Short enough that the length bound alone would keep the second line.
    line, _ = await _logged("first line\nsecond line", caplog)
    assert "first line" in line
    assert "second line" not in line
    assert "\n" not in line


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


async def _writer_reply(cause: str) -> dict[str, JsonValue]:
    """The whole reply body the real writer gives for one refused Done write."""
    handler = writer.HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _Refusing(cause)
    )
    result = await handler.handle(_done_request(uuid4()))
    return cast("dict[str, JsonValue]", result.model_dump(mode="json"))


async def _closer_error(cause: str) -> str:
    """The text the sprint closer raises for that reply."""
    body = await _writer_reply(cause)

    def refused(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=uuid4(),
                command_topic="c",
                command_envelope_id=uuid4(),
                terminal_topic="t",
            ),
            failed=True,
            payload=body,
        )

    with pytest.raises(RuntimeError) as raised:
        await asyncio.to_thread(
            BusTicketCall(call=refused, approval=approval_of(_TICKET)),
            {
                "operation": "transition",
                "ticket_id": _TICKET,
                "state": "Done",
                "idempotency_key": "k",
            },
        )
    return str(raised.value)


async def test_the_sprint_closers_error_carries_the_cause() -> None:
    error = await _closer_error(_CAUSE)
    assert "done_write_refused" in error
    assert _CAUSE in error


async def test_a_row_cut_at_500_keeps_the_reason_the_code_and_a_300_character_cause() -> (
    None
):
    cause = "c" * 299 + "!"
    # The sprint closer's recorded rows keep the first 500 characters.
    row = (await _closer_error(cause))[:500]
    assert "done_write_refused" in row
    assert "done_write_gate_refused" in row
    assert cause in row


async def test_a_cause_too_long_for_the_row_is_what_gets_cut() -> None:
    error = await _closer_error("c" * 2000)
    assert error.index("done_write_refused") < error.index("done_write_gate_refused")
    assert error.index("done_write_gate_refused") < error.index("ccc")
    assert error.endswith("c" * 2000)
