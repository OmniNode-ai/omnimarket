# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The regression ticket's bus writer reads a certified create's (written, completed) pair, never only a lone completed answer (OMN-26715).

Exemplar: test_regression_ticket.py (the writer protocol and its fake).
The ticket write node answers a certified create with a tuple of its written event and its
completed terminal, so a writer that tested only for a lone completed answer called every
successful create a refusal.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
    handler_regression_ticket as module,
)


class _Node:
    def __init__(self, answer: object) -> None:
        self._answer = answer

    async def handle(self, request: object) -> object:
        return self._answer


def _writer(answer: object) -> module.BusTicketWriter:
    writer = module.BusTicketWriter.__new__(module.BusTicketWriter)
    writer._lane = "q-test"
    writer._node = cast(Any, _Node(answer))
    return writer


def _request() -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest(
        operation=EnumTicketOperation.CREATE,
        title="t",
        description="d",
        team="OMN",
    )


def _completed() -> ModelTicketWriteCompleted:
    return ModelTicketWriteCompleted(
        correlation_id=uuid4(),
        operation=EnumTicketOperation.CREATE,
        idempotency_key="k",
        requested_by_lane="q-test",
        result=ModelCreateTicketResult(ticket_id="OMN-1", ticket_url="https://x/OMN-1"),
    )


def test_tuple_answer_returns_the_completed_result() -> None:
    answer = (object(), _completed())
    result = _writer(answer).send(_request())
    assert result.ticket_id == "OMN-1"


def test_lone_completed_answer_still_returns_its_result() -> None:
    assert _writer(_completed()).send(_request()).ticket_id == "OMN-1"


def test_failed_answer_names_its_cause() -> None:
    failed = ModelTicketWriteFailed(
        correlation_id=uuid4(),
        operation=EnumTicketOperation.CREATE,
        idempotency_key="k",
        requested_by_lane="q-test",
        reason="r",
        terminal_failure_cause="gate-refused",
    )
    with pytest.raises(RuntimeError, match="gate-refused"):
        _writer(failed).send(_request())
