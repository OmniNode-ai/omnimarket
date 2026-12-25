# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A work ledger rows read costs at most the rows it returns, never the window (OMN-27462).

The dev runtime read and parsed a 3 day window of 456k to 804k rows to answer a default rows query,
a lane-filtered query or any read cut to 1000 rows. The fixture store holds 500k rows, builds a record
only when a read asks for it, and counts every record it hands back.
"""

from __future__ import annotations

import time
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

ROWS = 500_000
LANES = 30
FIRST = NOW - timedelta(seconds=ROWS)


def _row(index: int) -> ModelWorkLedgerRowRecord:
    stamp = FIRST + timedelta(seconds=index)
    raw = f"{stamp.strftime('%Y-%m-%dT%H:%M:%SZ')} | STATUS | lane=lane-{index % LANES} | n={index}"
    return ModelWorkLedgerRowRecord.model_construct(
        row_id=f"r{index:06d}",
        row_ts=stamp,
        row_type="STATUS",
        row_lane=f"lane-{index % LANES}",
        text=raw,
        raw_row=raw,
        source="test",
        projected_at=stamp,
    )


class _HugeLedger:
    """A 500k row store that builds the rows a read asks for and counts them."""

    def __init__(self) -> None:
        self.returned = 0
        self.counted_to = 0

    def _indexes(self, since: datetime | None, until: datetime) -> range:
        first = 0 if since is None else max(0, int((since - FIRST).total_seconds()))
        last = min(ROWS - 1, int((until - FIRST).total_seconds()))
        return range(first, last + 1)

    def _matching(
        self, since: datetime | None, until: datetime, contains: tuple[str, ...]
    ) -> list[int]:
        wanted = [c for c in contains if c.startswith("lane-")]
        return [
            i
            for i in self._indexes(since, until)
            if all(w == f"lane-{i % LANES}" for w in wanted)
        ]

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        out = tuple(_row(i) for i in self._indexes(since, until))
        self.returned += len(out)
        return out

    def read_newest_rows(
        self, *, since: datetime | None, until: datetime, limit: int
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        picked = list(self._indexes(since, until))[-limit:]
        self.returned += len(picked)
        return tuple(_row(i) for i in picked)

    def read_newest_rows_matching(
        self,
        *,
        since: datetime | None,
        until: datetime,
        limit: int,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None = None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        picked = self._matching(since, until, contains)[-limit:]
        self.returned += len(picked)
        return tuple(_row(i) for i in picked)

    def count_rows_up_to(
        self,
        *,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None,
        stop: int,
    ) -> int:
        count = min(stop, len(self._indexes(since, until)))
        self.counted_to = count
        return count

    def read_parity_receipts(
        self, *, since: datetime, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()

    def freshness(self, *, until: datetime) -> tuple[datetime | None, datetime | None]:
        return NOW, NOW

    def read_history(
        self, *, ledger_id: str, first_seq: int, last_seq: int, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()


def _ask(ledger: _HugeLedger, **fields: object):
    handler = HandlerWorkLedgerQuery(reader=ledger, now=lambda: NOW)
    return handler.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=CORRELATION,
            query=EnumWorkLedgerQueryKind.ROWS,
            now=NOW,
            **fields,
        )
    )


def test_ledger_default_read_row_bound() -> None:
    ledger = _HugeLedger()
    result = _ask(ledger, since=NOW - timedelta(days=3))
    assert ledger.returned <= 1000
    assert len(result.rows) == 1000
    assert result.rows[-1].row_id == f"r{ROWS - 1:06d}"
    assert result.truncated is True


def test_ledger_default_read_row_bound_with_no_since() -> None:
    ledger = _HugeLedger()
    result = _ask(ledger)
    assert ledger.returned <= 1000
    assert len(result.rows) == 1000


def test_ledger_lane_read_narrowed() -> None:
    ledger = _HugeLedger()
    result = _ask(ledger, lane="lane-3", limit=50)
    assert ledger.returned <= 50
    assert len(result.rows) == 50
    assert {r.row_lane for r in result.rows} == {"lane-3"}
    assert result.rows[-1].row_id == f"r{ROWS - 1 - ((ROWS - 1 - 3) % LANES):06d}"


def test_ledger_lane_read_narrowed_by_default_limit() -> None:
    ledger = _HugeLedger()
    result = _ask(ledger, lane="lane-7")
    assert ledger.returned <= 1000
    assert len(result.rows) == 1000
    assert {r.row_lane for r in result.rows} == {"lane-7"}


def test_ledger_read_over_bound_refused() -> None:
    ledger = _HugeLedger()
    started = time.monotonic()
    result = _ask(ledger, full=True, since=NOW - timedelta(days=3))
    elapsed = time.monotonic() - started
    assert result.status == "refused"
    assert result.refusal is not None
    assert result.refusal.code == "rows_over_bound"
    assert result.refusal.bound_rows == 50_000
    assert result.refusal.store_rows == 50_001
    assert ledger.returned == 0
    assert elapsed < 2.0


def test_ledger_read_under_bound_is_not_refused() -> None:
    """Positive control: a window of at most the bound is read as before."""
    ledger = _HugeLedger()
    result = _ask(ledger, full=True, since=NOW - timedelta(seconds=40_000))
    # the answer bound may still refuse a large answer; the row bound did not
    assert result.refusal is None or result.refusal.code != "rows_over_bound"
    assert ledger.returned == 40_000
