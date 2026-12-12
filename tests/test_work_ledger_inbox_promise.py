# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The inbox verb surfaces a self-addressed promise MSG with its due time (OMN-27483)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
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

NOW = datetime(2026, 12, 12, 20, tzinfo=UTC)
LANE = "lane-a"
ROWS = (
    f"2026-12-12T08:00:00Z | MSG | id=p-past | from={LANE} | to={LANE} | due=2026-12-12T12:00:00Z | send the report",
    f"2026-12-12T08:01:00Z | MSG | id=p-future | from={LANE} | to={LANE} | due=2026-12-13T12:00:00Z | check the deploy",
    f"2026-12-12T08:02:00Z | MSG | id=p-cond | from={LANE} | to={LANE} | after=2026-12-14T00:00:00Z | revisit when the beta opens",
    f"2026-12-12T08:03:00Z | MSG | id=p-done | from={LANE} | to={LANE} | due=2026-12-12T09:00:00Z | already handled",
    f"2026-12-12T09:30:00Z | ACK | re=p-done | lane={LANE} | done",
    f"2026-12-12T09:40:00Z | MSG | id=plain | from=other | to={LANE} | an ordinary message",
)


def _records() -> tuple[ModelWorkLedgerRowRecord, ...]:
    return tuple(
        ModelWorkLedgerRowRecord(
            row_id=work_ledger_row_id(raw),
            row_ts=datetime.strptime(raw[:20], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            ),
            row_type=raw.split(" | ")[1],
            row_lane=None,
            text=raw,
            raw_row=raw,
            source="onex-ledger",
            projected_at=NOW,
        )
        for raw in ROWS
    )


def _entries() -> list[tuple[str, str | None]]:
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
    return [(e.row.text.split(" | ")[2], e.promise) for e in box.entries]


def test_inbox_overdue_promise() -> None:
    entries = _entries()
    assert entries[0] == ("id=p-past", "overdue")
    assert entries.index(("id=p-past", "overdue")) < entries.index(
        ("id=p-future", "pending")
    )


def test_inbox_future_and_conditional_promise() -> None:
    entries = _entries()
    assert ("id=p-future", "pending") in entries
    assert ("id=p-cond", "conditional") in entries
    assert ("id=plain", None) in entries


def test_inbox_acked_promise_closed() -> None:
    assert "id=p-done" not in [i for i, _ in _entries()]


def test_inbox_lines_name_the_mark_and_the_text() -> None:
    node = HandlerWorkLedgerQuery(reader=FakeReader(_records()), now=lambda: NOW)
    result = node.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=uuid4(),
            query=EnumWorkLedgerQueryKind.INBOX,
            lanes=(LANE,),
            now=NOW,
        )
    )
    joined = "\n".join(result.lines)
    assert "OVERDUE" in joined
    assert "send the report" in joined
    assert "CONDITIONAL" in joined
    assert "revisit when the beta opens" in joined
