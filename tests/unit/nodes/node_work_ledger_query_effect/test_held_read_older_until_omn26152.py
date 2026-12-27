# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A later page of an older cursor is cut from the held read, not rebuilt (OMN-26152).

A cursor page reads to the window end its cursor names. When another poller has since held a
newer read of the same shape, the older page's until is older than the held one. The hold must
serve it (cut to the asked until), and a rebuilt read must never replace a newer hold: otherwise
every evicted page rebuilds the whole window and the rebuild's hold is the older one.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    ModelRowsWindowCacheSettings,
    RowsWindowCache,
)

pytestmark = pytest.mark.unit

T1 = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)
T2 = T1 + timedelta(hours=1)
SINCE_LATE = datetime(2026, 11, 9, 10, 3, tzinfo=UTC)
SINCE_EARLY = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)


class _CountingReader(InMemoryWorkLedgerQueryReader):
    def __init__(self) -> None:
        super().__init__(now=lambda: T1)
        self.reads = 0

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.reads += 1
        return super().read_rows(since=since, until=until)


def _ask(
    since: datetime, now: datetime, cursor: str | None = None
) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "query": EnumWorkLedgerQueryKind.ROWS,
            "since": since,
            "kinds": ("STATUS",),
            "page_size": 2,
            "now": now,
            "cursor": cursor,
        }
    )


def _paths(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage().split("path=")[1].split()[0]
        for r in caplog.records
        if "work ledger window read" in r.getMessage()
    ]


def test_second_page_of_an_older_cursor_is_held_not_rebuilt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reader = _CountingReader()
    for minute in range(12):
        raw = f"2026-11-09T10:{minute:02d}:00Z | STATUS | lane=lane-a | scenario=r{minute} | green"
        assert reader.ingest({"row_id": f"row-{minute}", "raw_row": raw})
    cache = RowsWindowCache(
        ModelRowsWindowCacheSettings(
            ttl_seconds=600, max_windows=1, max_read_windows=16, max_held_rows=100000
        )
    )
    node = HandlerWorkLedgerQuery(
        reader=reader, rows_window_cache=cache, now=lambda: T1
    )
    with caplog.at_level(logging.INFO):
        first = node.handle(_ask(SINCE_LATE, T1))
        # a second poller with an earlier start holds a newer read and evicts the first page window
        node.handle(_ask(SINCE_EARLY, T2))
        assert reader.reads == 2
        caplog.clear()
        assert first.next_cursor is not None
        second = node.handle(_ask(SINCE_LATE, T2, first.next_cursor))
    assert second.status == "ok"
    assert second.lines == first.lines.__class__(
        f"2026-11-09T10:{m:02d}:00Z | STATUS | lane=lane-a | scenario=r{m} | green"
        for m in (5, 6)
    )
    assert reader.reads == 2
    assert _paths(caplog) == ["held"]


def test_an_older_until_read_leaves_the_newer_hold_in_place(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reader = _CountingReader()
    for minute in range(12):
        raw = f"2026-11-09T10:{minute:02d}:00Z | STATUS | lane=lane-a | scenario=r{minute} | green"
        assert reader.ingest({"row_id": f"row-{minute}", "raw_row": raw})
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: T1)
    with caplog.at_level(logging.INFO):
        node.handle(_ask(SINCE_EARLY, T2))
        node.handle(_ask(SINCE_LATE, T1))
        caplog.clear()
        # the older, narrower read must not have replaced the wider, newer hold
        node.handle(_ask(SINCE_EARLY, T2))
    assert reader.reads == 1
    assert _paths(caplog) == ["held"]
