# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The inbox verb surfaces self-addressed promise MSG rows by due time (OMN-27483, plan RC.5).

A promise is a MSG a lane addressed to itself. ``due=<UTC>`` in the past reads overdue, in the future
pending; ``after=``/``until=`` reads conditional with its text; an ACKed promise is closed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.handlers.work_ledger_text import ledger_row_stamp
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from tests.test_golden_chain_work_ledger_query import FakeReader

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)
LANE = "lane-x"
ROWS = (
    f"2026-12-12T10:00:00Z | MSG | from={LANE} | to={LANE} | id=p-over | due=2026-12-12T12:00:00Z | send the report",
    f"2026-12-12T10:01:00Z | MSG | from={LANE} | to={LANE} | id=p-future | due=2026-12-13T12:00:00Z | rotate the log",
    f"2026-12-12T10:02:00Z | MSG | from={LANE} | to={LANE} | id=p-cond | after=ticket-9-merged | resume the sweep",
    f"2026-12-12T10:03:00Z | MSG | from={LANE} | to={LANE} | id=p-acked | due=2026-12-12T11:00:00Z | already done",
    f"2026-12-12T11:30:00Z | ACK | from={LANE} | re=p-acked | done",
)


def _records() -> tuple[ModelWorkLedgerRowRecord, ...]:
    return tuple(
        ModelWorkLedgerRowRecord(
            row_id=work_ledger_row_id(raw),
            row_ts=ledger_row_stamp(raw),
            row_type=raw.split(" | ")[1].strip(),
            row_lane=LANE,
            text=raw,
            raw_row=raw,
            source="onex-ledger",
            projected_at=NOW,
        )
        for raw in ROWS
    )


def _inbox() -> list[tuple[str, str | None]]:
    node = HandlerWorkLedgerQuery(reader=FakeReader(_records()), now=lambda: NOW)
    result = node.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=uuid4(),
            query=EnumWorkLedgerQueryKind.INBOX,
            lanes=(LANE,),
            now=NOW,
        )
    )
    assert result.error is None
    (box,) = result.inbox
    return [(e.row.text, e.promise) for e in box.entries]


def _state(text_part: str) -> str | None:
    return next((p for t, p in _inbox() if text_part in t), None)


def test_inbox_overdue_promise() -> None:
    assert _state("send the report") == "overdue"
    assert _inbox()[0][1] == "overdue"  # overdue sorts first


def test_inbox_future_and_conditional_promise() -> None:
    assert _state("rotate the log") == "pending"
    assert _state("resume the sweep") == "conditional"
    assert any("resume the sweep" in t for t, _ in _inbox())


def test_inbox_acked_promise_closed() -> None:
    assert _state("already done") is None
    assert not any("already done" in t for t, _ in _inbox())


def test_inbox_promise_due_cell_admitted_on_self_addressed_msg() -> None:
    from omnimarket.nodes.node_onex_ledger_admission_compute.handlers.handler_onex_ledger_admission import (
        HandlerOnexLedgerAdmission,
    )
    from omnimarket.nodes.node_onex_ledger_admission_compute.models.model_onex_ledger_admission import (
        ModelOnexLedgerAdmissionRequest,
    )

    row = ROWS[0].replace("p-over", "p-new")
    request = ModelOnexLedgerAdmissionRequest(
        argv=["x", "--append", row],
        append_rows_text=None,
        override_resolved="/p",
        default_resolved="/p",
        project_names={"/p": "omnibase-internal"},
    )
    result = HandlerOnexLedgerAdmission().handle(request)
    assert result.action == "run", result.stdout_lines
