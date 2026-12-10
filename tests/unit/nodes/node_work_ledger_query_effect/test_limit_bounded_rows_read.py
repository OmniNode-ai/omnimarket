# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A limit-bounded rows query reads only the newest rows from the store (OMN-27272).

``onex ledger query rows --limit 1`` used to read the whole bounded window (59k to 141k rows on
dev), parse it, and cut the last row, so it queued behind every other window read of the one
partition. A rows query that names a limit and narrows by nothing else reads the newest ``limit``
rows in the store. The fixture ledger is 140k rows; the reader counts every row it hands back.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from datetime import datetime, timedelta

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    NOW,
)

pytestmark = pytest.mark.unit

ROWS = 140_000
FIRST = NOW - timedelta(seconds=ROWS)


def _row(index: int) -> ModelWorkLedgerRowRecord:
    stamp = FIRST + timedelta(seconds=index)
    raw = f"{stamp.strftime('%Y-%m-%dT%H:%M:%SZ')} | STATUS | lane=lane-{index % 30} | n={index}"
    return ModelWorkLedgerRowRecord.model_construct(
        row_id=f"r{index:06d}",
        row_ts=stamp,
        row_type="STATUS",
        row_lane=f"lane-{index % 30}",
        text=raw,
        raw_row=raw,
        source="test",
        projected_at=stamp,
    )


class _BigLedger:
    """A 140k row store that counts the rows it returns."""

    def __init__(self) -> None:
        self.rows = [_row(i) for i in range(ROWS)]
        self.returned = 0
        self.returned_by_thread: Counter[int] = Counter()

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        out = tuple(
            r
            for r in self.rows
            if r.row_ts <= until and (since is None or r.row_ts >= since)
        )
        self.returned += len(out)
        self.returned_by_thread[threading.get_ident()] += len(out)
        return out

    def read_newest_rows(
        self, *, since: datetime | None, until: datetime, limit: int
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        out = tuple(
            r
            for r in self.rows[-limit:]
            if r.row_ts <= until and (since is None or r.row_ts >= since)
        )
        self.returned += len(out)
        self.returned_by_thread[threading.get_ident()] += len(out)
        return out

    def read_parity_receipts(
        self, *, since: datetime, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()

    def freshness(self, *, until: datetime) -> tuple[datetime | None, datetime | None]:
        return self.rows[-1].row_ts, self.rows[-1].projected_at

    def read_history(
        self, *, ledger_id: str, first_seq: int, last_seq: int, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()


def _ask(ledger: _BigLedger, **fields: object):
    handler = HandlerWorkLedgerQuery(reader=ledger, now=lambda: NOW)
    return handler.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=CORRELATION,
            query=EnumWorkLedgerQueryKind.ROWS,
            now=NOW,
            **fields,
        )
    )


@pytest.mark.parametrize("limit", [1, 25])
def test_limit_bounded_rows_query_reads_only_the_newest_rows(limit: int) -> None:
    ledger = _BigLedger()
    result = _ask(ledger, limit=limit)
    assert ledger.returned <= limit
    assert len(result.rows) == limit
    assert [r.row_id for r in result.rows] == [
        f"r{i:06d}" for i in range(ROWS - limit, ROWS)
    ]


def test_limit_bounded_rows_query_filtered_still_reads_the_window() -> None:
    """Positive control: a lane filter is not narrowed by the newest-rows read, so it reads the window."""
    ledger = _BigLedger()
    result = _ask(ledger, limit=1, lane="lane-3")
    assert ledger.returned > 1
    assert len(result.rows) == 1


def test_limit_bounded_rows_query_answers_under_three_seconds_beside_a_heavy_reader() -> (
    None
):
    """A limit=1 query answers inside the bound while a lane-filtered query reads the whole window in a loop."""
    ledger = _BigLedger()
    stop = threading.Event()
    heavy_reads: list[int] = []

    def heavy() -> None:
        while not stop.is_set():
            _ask(ledger, limit=1, lane="lane-3")
            heavy_reads.append(1)

    reader = threading.Thread(target=heavy, daemon=True)
    reader.start()
    try:
        while not heavy_reads:
            time.sleep(0.01)
        asking = threading.get_ident()
        before = ledger.returned_by_thread[asking]
        started = time.monotonic()
        result = _ask(ledger, limit=1)
        elapsed = time.monotonic() - started
        read_by_the_query = ledger.returned_by_thread[asking] - before
    finally:
        stop.set()
        reader.join(timeout=30)
    assert len(result.rows) == 1
    # the heavy reader's rows are counted on its own thread: the limit=1 query itself reads one row, never the window
    assert read_by_the_query <= 1
    assert elapsed < 3.0
