# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe's bus ticket writer reads the completion out of a draft write's answer pair (OMN-26715).

Exemplar: test_regression_ticket.py (same node, same writer protocol).
"""

from __future__ import annotations

import uuid

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketContractWritten,
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_regression_ticket import (
    BusTicketWriter,
)

_REQUEST = ModelCreateTicketRequest(
    operation=EnumTicketOperation.READ, ticket_id="OMN-1"
)


def _completed() -> ModelTicketWriteCompleted:
    return ModelTicketWriteCompleted(
        correlation_id=uuid.uuid4(),
        operation=EnumTicketOperation.READ,
        idempotency_key="k",
        requested_by_lane="lane",
        result=ModelCreateTicketResult(ticket_id="OMN-1"),
    )


class _Node:
    def __init__(self, answer: object) -> None:
        self._answer = answer

    async def handle(self, request: object) -> object:
        return self._answer


def _writer(answer: object) -> BusTicketWriter:
    writer = BusTicketWriter.__new__(BusTicketWriter)
    writer._lane = "lane"  # type: ignore[attr-defined]
    writer._node = _Node(answer)  # type: ignore[attr-defined]
    return writer


@pytest.mark.unit
def test_pair_answer_returns_the_completion() -> None:
    completed = _completed()
    written = ModelTicketContractWritten.model_construct()
    result = _writer((written, completed)).send(_REQUEST)
    assert result == completed.result


@pytest.mark.unit
def test_lone_completion_still_reads() -> None:
    completed = _completed()
    assert _writer(completed).send(_REQUEST) == completed.result


@pytest.mark.unit
def test_failed_answer_raises_its_cause() -> None:
    failed = ModelTicketWriteFailed(
        correlation_id=uuid.uuid4(),
        operation=EnumTicketOperation.READ,
        idempotency_key="k",
        requested_by_lane="lane",
        reason="r",
        terminal_failure_cause="linear_down",
    )
    with pytest.raises(RuntimeError, match="linear_down"):
        _writer(failed).send(_REQUEST)
