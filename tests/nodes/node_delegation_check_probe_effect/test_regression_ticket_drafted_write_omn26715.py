"""A drafted ticket write answers a (written event, completion) pair; the bus writer reads the completion."""

from __future__ import annotations

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketContractWritten,
    ModelTicketWriteCompleted,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_regression_ticket import (
    BusTicketWriter,
)


class _DraftNode:
    def __init__(self, answer: object) -> None:
        self._answer = answer

    async def handle(self, command: object) -> object:
        return self._answer


def _writer(answer: object) -> BusTicketWriter:
    writer = BusTicketWriter.__new__(BusTicketWriter)
    writer._lane = "lane"
    writer._node = _DraftNode(answer)  # type: ignore[assignment]
    return writer


def _request() -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest(operation=EnumTicketOperation.CREATE, title="t")


def test_a_drafted_write_pair_yields_its_completion_result() -> None:
    written = ModelTicketContractWritten.model_construct(ticket_id="OMN-1")
    completed = ModelTicketWriteCompleted.model_construct(result="the-result")
    pair = (written, completed)
    # Control: a bare completion answers the same result as the pair.
    assert _writer(completed).send(_request()) == "the-result"
    assert _writer(pair).send(_request()) == "the-result"
