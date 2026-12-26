# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node writes one line per request naming who asked (OMN-27938 AC10)."""

from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.linear_wire_fake import (
    Clock,
    Handler,
    Linear,
    use_store,
)

pytestmark = pytest.mark.unit

_LOGGER = "omnimarket"


def _request(**fields: object) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "idempotency_key": uuid4().hex,
            "requested_by_lane": "lane-queue-fill",
            **fields,
        }
    )


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("ticket request:")
    ]


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch) -> HandlerLinearTicketWriteEffect:
    use_store(monkeypatch, {"read_copy_max_age_ceiling_s": 900})
    Linear(monkeypatch)
    copies = TicketReadCopies(clock=Clock())
    return HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: Handler(read_copies=copies)
    )


def test_each_request_logs_asker_operation_ticket_and_copy(
    node: HandlerLinearTicketWriteEffect, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)

    async def run() -> None:
        await node.handle(_request(operation="read", ticket_id="OMN-2"))
        await node.handle(_request(operation="read", ticket_id="OMN-2", max_age_s=600))
        await node.handle(
            _request(
                operation="read_batch",
                ticket_ids=["OMN-2", "OMN-3"],
                max_age_s=600,
                requested_by_lane="node_dod_verify",
            )
        )

    asyncio.run(run())

    first, second, batch = _lines(caplog)
    assert (
        "asker=lane-queue-fill run=- operation=read ticket=OMN-2 shared_copy=no"
        in first
    )
    assert "operation=read ticket=OMN-2 shared_copy=yes" in second
    assert (
        "asker=node_dod_verify run=- operation=read_batch ticket=OMN-2,OMN-3 shared_copy=1/2"
        in batch
    )


def test_a_failed_request_still_logs_its_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)

    class _Boom:
        def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
            raise RuntimeError("secret-bearing text")

    node = HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: _Boom())
    asyncio.run(node.handle(_request(operation="comment", ticket_id="OMN-2", body="n")))

    (line,) = _lines(caplog)
    assert "operation=comment ticket=OMN-2 shared_copy=n/a" in line
    assert "secret-bearing" not in line


def test_a_request_with_no_asker_is_refused_and_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)

    with pytest.raises(ValidationError):
        ModelTicketWriteRequest.model_validate(
            {
                "correlation_id": uuid4(),
                "idempotency_key": "k",
                "operation": "read",
                "ticket_id": "OMN-2\nticket request: asker=forged",
            }
        )

    assert _lines(caplog) == [
        "ticket request: asker=not-named operation=read ticket=invalid refused"
    ]
