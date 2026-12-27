# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rows read that names a ticket or a pull request is narrowed in the store (OMN-24239).

One lane read single tickets over windows of many days. Each such read fetched every row of the
window and shared the held window of the unfiltered read, so it evicted that window too, and the
other readers of the work record waited behind the rebuilds. The store now keeps only rows whose
text holds the ticket or pull request, a superset of what the exact filter keeps, and the held
window is keyed by the ticket and pull request.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    PostgresWorkLedgerQueryReader,
    ProtocolWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=14)


class _Clock:
    def __init__(self) -> None:
        self.value = NOW

    def __call__(self) -> datetime:
        return self.value

    def tick(self) -> None:
        self.value += timedelta(seconds=1)


class _Recording(InMemoryWorkLedgerQueryReader):
    """The in-memory store, recording what each window read asked it to narrow by."""

    def __init__(self, *, now: Callable[[], datetime]) -> None:
        super().__init__(now=now)
        self.whole_reads = 0
        self.matching: list[tuple[str, ...]] = []
        self.appended: list[tuple[str, ...]] = []

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.whole_reads += 1
        return super().read_rows(since=since, until=until)

    def read_rows_matching(
        self,
        *,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None = None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.matching.append(contains)
        # the in-memory base reads the whole window through read_rows: not a whole read of the store
        before = self.whole_reads
        rows = super().read_rows_matching(
            since=since, until=until, kinds=kinds, contains=contains, term=term
        )
        self.whole_reads = before
        return rows

    def read_rows_projected_since(
        self,
        *,
        after: datetime,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None = None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.appended.append(contains)
        before = len(self.matching)
        rows = super().read_rows_projected_since(
            after=after,
            since=since,
            until=until,
            kinds=kinds,
            contains=contains,
            term=term,
        )
        del self.matching[before:]
        return rows


class _Counting(_Recording):
    """Adds the store-side count and newest read, so the row bound is checked."""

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
        return self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=contains, term=term
        )[-limit:]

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
        before = len(self.matching)
        rows = self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=contains, term=term
        )
        del self.matching[before:]
        return min(stop, len(rows))


def _row(minute: int, cells: str) -> str:
    return f"2026-11-09T10:{minute:02d}:00Z | STATUS | lane=lane-a | {cells}"


ROWS = (
    "ticket=OMN-1 | pr=omnimarket#11 | one",
    "ticket=OMN-2 | pr=omnimarket#22 | two",
    "ticket=OMN-10 | pr=omnimarket#111 | a longer name that holds OMN-1",
    "related=OMN-1,OMN-2 | three",
    "text that names OMN-1 and omnimarket#11 in passing",
    "ticket=OMN-3 | four",
)


def _ledger(
    clock: _Clock, kind: type[_Recording] = _Recording
) -> tuple[_Recording, HandlerWorkLedgerQuery]:
    reader = kind(now=clock)
    for minute, cells in enumerate(ROWS):
        clock.tick()
        assert reader.ingest(
            {"row_id": f"row-{minute}", "raw_row": _row(minute, cells)}
        )
    return reader, HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)


def _ask(**fields: object) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "query": EnumWorkLedgerQueryKind.ROWS,
            "since": SINCE,
            "full": True,
            **fields,
        }
    )


def _lines(result: ModelWorkLedgerQueryResult) -> list[str]:
    assert result.error is None
    return [r.raw_row for r in result.rows]


@pytest.mark.parametrize(
    ("fields", "asked"),
    [
        ({"ticket": "OMN-1"}, ("OMN-1",)),
        ({"pr": "omnimarket#11"}, ("omnimarket#11",)),
        ({"lane": "lane-a", "ticket": "OMN-1"}, ("lane-a", "OMN-1")),
    ],
)
@pytest.mark.parametrize("shape", [{}, {"full": False, "page_size": 2}])
def test_a_named_read_with_a_start_asks_the_store_for_that_name(
    fields: dict[str, object], asked: tuple[str, ...], shape: dict[str, object]
) -> None:
    reader, node = _ledger(_Clock())
    node.handle(_ask(**{**fields, **shape}))
    assert reader.matching == [asked]
    assert reader.whole_reads == 0


@pytest.mark.parametrize(
    "fields",
    [
        {"ticket": "OMN-1"},
        {"ticket": "OMN-2"},
        {"pr": "omnimarket#11"},
        {"ticket": "OMN-1", "pr": "omnimarket#11"},
        {"ticket": "OMN-404"},
    ],
)
def test_the_narrowed_answer_equals_the_unnarrowed_answer(
    fields: dict[str, object],
) -> None:
    clock = _Clock()
    _, node = _ledger(clock)
    reader, _ = _ledger(_Clock())
    # A reader with no store-side narrowing at all: the whole-window read.
    whole = InMemoryWorkLedgerQueryReader(now=_Clock())
    for record in reader.read_rows(since=None, until=NOW):
        whole.ingest({"row_id": record.row_id, "raw_row": record.raw_row})
    plain = HandlerWorkLedgerQuery(
        reader=cast(ProtocolWorkLedgerQueryReader, _Unnarrowed(whole)),
        now=lambda: NOW,
    )
    narrowed = node.handle(_ask(**fields))
    unnarrowed = plain.handle(_ask(**fields))
    assert _lines(narrowed) == _lines(unnarrowed)
    assert narrowed.matched == unnarrowed.matched


class _Unnarrowed:
    """Only the whole-window read: the store cannot narrow."""

    def __init__(self, inner: InMemoryWorkLedgerQueryReader) -> None:
        self.read_rows = inner.read_rows
        self.read_parity_receipts = inner.read_parity_receipts
        self.freshness = inner.freshness
        self.read_history = inner.read_history


def test_an_unfiltered_read_keeps_its_held_window_across_a_ticket_read() -> None:
    reader, node = _ledger(_Clock())
    first = node.handle(_ask())
    assert reader.whole_reads == 1
    node.handle(_ask(ticket="OMN-1"))
    again = node.handle(_ask())
    assert reader.whole_reads == 1
    assert _lines(again) == _lines(first)
    assert again.freshness == first.freshness


def test_a_pull_request_read_keeps_its_own_held_window() -> None:
    reader, node = _ledger(_Clock())
    first = node.handle(_ask())
    one = node.handle(_ask(pr="omnimarket#11"))
    two = node.handle(_ask(pr="omnimarket#22"))
    assert reader.matching == [("omnimarket#11",), ("omnimarket#22",)]
    assert _lines(one) != _lines(two)
    assert _lines(node.handle(_ask())) == _lines(first)
    assert reader.whole_reads == 1


def test_two_tickets_never_share_a_held_window() -> None:
    reader, node = _ledger(_Clock())
    one = node.handle(_ask(ticket="OMN-1"))
    two = node.handle(_ask(ticket="OMN-2"))
    assert reader.matching == [("OMN-1",), ("OMN-2",)]
    assert _lines(one) != _lines(two)
    assert _lines(node.handle(_ask(ticket="OMN-1"))) == _lines(one)
    assert _lines(node.handle(_ask(ticket="OMN-2"))) == _lines(two)
    assert len(reader.matching) == 2


def test_an_appended_row_reaches_a_held_ticket_window_narrowed() -> None:
    clock = _Clock()
    reader, node = _ledger(clock)
    before = node.handle(_ask(ticket="OMN-1"))
    clock.tick()
    assert reader.ingest(
        {"row_id": "row-new", "raw_row": _row(30, "ticket=OMN-1 | new")}
    )
    after = node.handle(_ask(ticket="OMN-1"))
    assert reader.appended == [("OMN-1",)]
    assert after.matched == before.matched + 1


def test_the_row_bound_counts_the_narrowed_rows() -> None:
    reader, node = _ledger(_Clock(), _Counting)
    node._rows_read_bound = 4
    assert node.handle(_ask()).status == "refused"
    answer = node.handle(_ask(ticket="OMN-2"))
    assert answer.status != "refused"
    assert answer.matched == 2
    assert reader.matching == [("OMN-2",)]


def test_the_sql_reader_narrows_by_every_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = object.__new__(PostgresWorkLedgerQueryReader)
    seen: list[tuple[str, tuple[object, ...]]] = []

    def query(sql: str, params: tuple[object, ...]) -> list[tuple[object, ...]]:
        seen.append((sql, params))
        return []

    monkeypatch.setattr(reader, "_query", query)
    reader.read_rows_matching(
        since=SINCE, until=NOW, kinds=(), contains=("lane-a", "OMN-1")
    )
    reader.read_rows_projected_since(
        after=SINCE, since=SINCE, until=NOW, kinds=(), contains=("OMN-1",)
    )
    assert seen[0][0].count("strpos(raw_row, %s) > 0") == 2
    assert seen[0][1] == (SINCE, NOW, "lane-a", "OMN-1")
    assert seen[1][0].count("strpos(raw_row, %s) > 0") == 1
    assert "projected_at >= %s" in seen[1][0]
    assert seen[1][1] == (SINCE, NOW, "OMN-1", SINCE)
