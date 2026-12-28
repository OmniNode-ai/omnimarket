# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A held window extended to a later ``until`` returns every row of the added span (OMN-28005).

A hold that ends at ``T`` was read ``WHERE row_ts <= T``. The rows stamped after ``T`` were never read, however early the
store projected them, so reading only the rows projected since the hold loses them. It happens whenever old rows reach the
store after newer ones (a backfill): on 2026-12-23 a read of 1 December to now answered ``ok`` with 6,051 rows after a
read of 1 to 10 December had answered 142,662, and the daily RSD report printed a baseline of no tickets.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)
START = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
MIDDLE = datetime(2026, 11, 5, 0, 0, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.value = NOW

    def __call__(self) -> datetime:
        return self.value

    def tick(self) -> None:
        self.value += timedelta(seconds=1)


def _ingest(
    reader: InMemoryWorkLedgerQueryReader, clock: _Clock, day: int, n: int
) -> None:
    clock.tick()
    row = f"2026-11-{day:02d}T10:{n:02d}:00Z | STATUS | lane=lane-a | scenario=d{day}n{n} | green"
    assert reader.ingest({"row_id": f"row-{day}-{n}", "raw_row": row})


def _ask(since: datetime, until: datetime | None) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "query": EnumWorkLedgerQueryKind.ROWS,
            "since": since,
            "until": until,
            "page_size": 200,
        }
    )


def _backfilled_store() -> tuple[_Clock, InMemoryWorkLedgerQueryReader]:
    """The newer rows were projected first; the older days were backfilled after them."""
    clock = _Clock()
    reader = InMemoryWorkLedgerQueryReader(now=clock)
    for day in (7, 8, 9):
        _ingest(reader, clock, day, 0)
    for day in (2, 3):
        _ingest(reader, clock, day, 0)
    return clock, reader


def test_a_later_window_after_an_earlier_one_returns_the_rows_projected_before_the_hold() -> (
    None
):
    _, reader = _backfilled_store()
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    assert node.handle(_ask(START, MIDDLE)).matched == 2
    whole = node.handle(_ask(START, None))
    assert whole.matched == 5, whole.lines
    fresh = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW).handle(
        _ask(START, None)
    )
    assert whole.lines == fresh.lines


def test_a_window_that_starts_where_the_hold_ends_returns_its_own_rows() -> None:
    _, reader = _backfilled_store()
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    assert node.handle(_ask(START, MIDDLE)).matched == 2
    assert node.handle(_ask(MIDDLE, None)).matched == 3


def test_a_row_projected_after_the_hold_and_stamped_inside_it_is_still_merged() -> None:
    clock, reader = _backfilled_store()
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    assert node.handle(_ask(START, MIDDLE)).matched == 2
    _ingest(reader, clock, 4, 0)
    assert node.handle(_ask(START, None)).matched == 6
