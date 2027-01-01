# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Keep every row of the pinned window or refuse the read."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    read_rows,
    read_ticket,
    title_ticket,
)

pytestmark = pytest.mark.unit
_END = datetime(2026, 12, 31, tzinfo=UTC)


class _Pages:
    def __init__(self, fault: str = "") -> None:
        self.cursors: list[str | None] = []
        self.fault = fault

    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        assert request.ticket == "OMN-987"
        assert request.pr is None
        assert request.until == _END
        assert not request.lines_only
        self.cursors.append(request.cursor)
        assert request.cursor in (None, "next")
        key = str(len(self.cursors))
        row = ModelWorkLedgerRowRecord(
            row_id=key,
            row_type="STATUS",
            row_lane="reader",
            source="db",
            row_ts=_END - timedelta(minutes=2),
            text=key,
            raw_row=key,
        )
        return ModelWorkLedgerQueryResult(
            correlation_id=request.correlation_id
            if self.fault != "id"
            else UUID(int=4),
            query=request.query,
            window_since=request.since,
            window_until=_END,
            matched=3 if self.fault == "missing" else 2,
            rows=(row,),
            lines=(row.text,),
            truncated=self.fault == "truncated",
            next_cursor="next" if not request.cursor or self.fault == "cycle" else None,
        )


def _window(port: _Pages) -> tuple[ModelWorkLedgerRowRecord, ...]:
    return read_rows(
        port,
        correlation_id=UUID(int=2),
        since=_END - timedelta(hours=3),
        until=_END,
        ticket="OMN-987",
        max_pages=3,
    )


def test_rows_point_read_carries_lines_and_total_across_pages() -> None:
    port = _Pages()
    assert [row.row_id for row in _window(port)] == ["1", "2"]
    assert port.cursors == [None, "next"]


@pytest.mark.parametrize("fault", ["missing", "truncated", "cycle", "id"])
def test_refuse_partial_window(fault: str) -> None:
    with pytest.raises(ValueError, match="ledger_"):
        _window(_Pages(fault))


def test_ticket_is_unambiguous_and_matched_to_reply() -> None:
    class _Tracker:
        def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
            assert request.operation == EnumTicketOperation.READ
            assert request.max_age_s == 0
            return ModelCreateTicketResult(
                operation=request.operation,
                status="read",
                ticket_status="Done",
                ticket_id="OMN-9871",
            )

    with pytest.raises(ValueError, match="ticket_not_unique"):
        title_ticket("OMN-987 and OMN-123")
    with pytest.raises(ValueError, match="ticket_read_mismatch"):
        read_ticket(_Tracker(), title_ticket("fix: [OMN-987]"))
