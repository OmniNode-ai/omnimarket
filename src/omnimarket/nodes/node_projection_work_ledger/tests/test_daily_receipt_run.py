# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23153: the daily receipt is run from the day's table rows and accepted-row topic rows."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.handlers.work_ledger_daily_receipt import (
    parse_verb_cell,
    read_daily_receipt_row,
)
from omnimarket.handlers.work_ledger_day_rows import LiveDayRows, accepted_row
from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_daily_receipt import (
    ModelDailyReceiptRow,
)

pytestmark = pytest.mark.unit

DAY = "2026-11-12"
NOW = datetime(2026, 11, 13, 0, 20, tzinfo=UTC)
CELL = "query:0,holds:0,inbox:2,catchup:err,open-rulings:0,open-claims:0"


def _row(n: int) -> ModelDailyReceiptRow:
    return ModelDailyReceiptRow(
        row_id=f"{n:064x}",
        ledger_seq=n,
        row_ts=datetime(2026, 11, 12, 10, n, tzinfo=UTC),
    )


class FakeDayRows:
    def __init__(
        self,
        table: Sequence[ModelDailyReceiptRow],
        topic: Sequence[ModelDailyReceiptRow],
    ) -> None:
        self.table, self.topic = tuple(table), tuple(topic)
        self.windows: list[tuple[datetime, datetime]] = []

    async def table_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]:
        self.windows.append((start, end))
        return self.table

    async def topic_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]:
        return self.topic


def _run(source: FakeDayRows, verbs: str = "not-run") -> str:
    return asyncio.run(read_daily_receipt_row(DAY, source, verbs, NOW))


def test_daily_receipt_exact_run_reads_both_sides_of_the_whole_day() -> None:
    rows = [_row(n) for n in range(1, 4)]
    source = FakeDayRows(rows, rows)
    out = _run(source)
    assert "| state=GREEN | table_rows=3 | topic_rows=3 | missing=0 | extra=0 |" in out
    assert source.windows == [
        (datetime(2026, 11, 12, tzinfo=UTC), datetime(2026, 11, 13, tzinfo=UTC))
    ]


def test_daily_receipt_planted_projection_row_run_reads_one_extra_and_red() -> None:
    rows = [_row(n) for n in range(1, 4)]
    out = _run(FakeDayRows([*rows, _row(9)], rows))
    assert "| state=RED |" in out
    assert "| extra=1 |" in out


def test_daily_receipt_verb_comparison_run_carries_the_given_verb_cell() -> None:
    rows = [_row(1)]
    assert f"| verb_diff={CELL} |" in _run(FakeDayRows(rows, rows), CELL)
    assert parse_verb_cell("not-run") is None


def test_daily_receipt_exact_run_reads_an_accepted_row_message() -> None:
    raw = "2026-11-12T10:01:00Z | STATUS | lane=a | x"
    value = json.dumps(
        {
            "payload": {
                "ledger_id": "rolling-work-ledger",
                "row_id": hashlib.sha256(raw.encode()).hexdigest(),
                "raw_row": raw,
                "source": "live",
                "ledger_seq": 7,
            }
        }
    ).encode()
    seen = datetime(2026, 11, 12, 10, 2, tzinfo=UTC)
    row = accepted_row(value, seen, "rolling-work-ledger")
    assert row is not None
    assert (row.ledger_seq, row.row_ts, row.seen_at) == (
        7,
        datetime(2026, 11, 12, 10, 1, tzinfo=UTC),
        seen,
    )
    assert accepted_row(value, seen, "another-ledger") is None
    with pytest.raises(ValidationError):
        accepted_row(b"{}", seen, "rolling-work-ledger")


def test_daily_receipt_exact_run_reads_the_table_through_the_shared_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    seen = datetime(2026, 11, 12, 10, 2, tzinfo=UTC)
    record = {
        "row_id": f"{1:064x}",
        "ledger_seq": 1,
        "row_ts": datetime(2026, 11, 12, 10, 1, tzinfo=UTC),
        "projected_at": seen,
    }

    async def connect(self: AsyncpgAdapter) -> None:
        calls.append(f"connect {self.dsn}")

    async def execute(
        self: AsyncpgAdapter, query: str, *params: object
    ) -> list[dict[str, object]]:
        calls.append(f"execute {params[0]}")
        return [record]

    async def close(self: AsyncpgAdapter) -> None:
        calls.append("close")

    monkeypatch.setattr(AsyncpgAdapter, "connect", connect)
    monkeypatch.setattr(AsyncpgAdapter, "execute", execute)
    monkeypatch.setattr(AsyncpgAdapter, "close", close)

    start, end = datetime(2026, 11, 12, tzinfo=UTC), datetime(2026, 11, 13, tzinfo=UTC)
    rows = asyncio.run(LiveDayRows("postgresql://db").table_rows(start, end))

    assert [(row.ledger_seq, row.seen_at) for row in rows] == [(1, seen)]
    assert calls == [
        "connect postgresql://db",
        "execute rolling-work-ledger",
        "close",
    ]
