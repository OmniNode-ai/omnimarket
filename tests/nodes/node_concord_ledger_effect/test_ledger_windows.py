# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger read over months, asked of the real work ledger query handler (OMN-28762).

The store is in memory; the handler's own window, row-count and answer-size bounds judge every request.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    BusConcordLedger,
    HandlerConcordLedger,
    load_settings,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerRequest,
    ModelConcordLedgerResult,
)
from omnimarket.nodes.node_concord_ledger_effect.protocols import (
    ConcordLedgerUnreadableError,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from tests.nodes.node_concord_ledger_effect.support import (
    NOW,
    Concord,
    Ledger,
    message,
    overrides,
)

pytestmark = pytest.mark.unit


class _CountingStore(InMemoryWorkLedgerQueryReader):
    """The in-memory store with the count and newest-rows reads the database reader has."""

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
        found = self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=contains, term=term
        )
        return found[-limit:]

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
        found = self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=contains, term=term
        )
        return min(len(found), stop)


class _Terminal:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.failed = False


class _QueryNode:
    """The bus query caller, answered in process by the query node's handler."""

    def __init__(self, clock: list[datetime]) -> None:
        self.store = _CountingStore(
            latest_row_types=frozenset({"STATUS"}), now=lambda: clock[0]
        )
        self.handler = HandlerWorkLedgerQuery(reader=self.store, now=lambda: clock[0])
        self.requests: list[ModelWorkLedgerQueryRequest] = []

    def add(self, row: str) -> None:
        assert self.store.ingest({"raw_row": row, "row_id": str(uuid4())})

    def ask(self, request: Any, _correlation_id: UUID) -> _Terminal:
        self.requests.append(request)
        answer = self.handler.handle(request)
        return _Terminal(answer.model_dump(mode="json"))

    def row_reads(self) -> list[ModelWorkLedgerQueryRequest]:
        return [r for r in self.requests if r.query is EnumWorkLedgerQueryKind.ROWS]


class _StoredLedger(Ledger):
    """Appends go to the file ledger and to the query node's store; reads go through the node."""

    def __init__(self, folder: Path, node: _QueryNode, bus: Any) -> None:
        super().__init__(folder)
        self.node = node
        self.bus = bus

    async def append(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt:
        receipt = await super().append(request)
        self.node.add(request.rows)
        return receipt

    async def recorded_rows(self, oldest_sent_at: datetime) -> tuple[str, ...]:
        reader = _reader(self.node, self.bus)
        return await reader.recorded_rows(oldest_sent_at)


def _reader(node: _QueryNode, bus: Any, **settings: Any) -> BusConcordLedger:
    return BusConcordLedger(
        bus=bus,
        principal="made-up",
        topic="onex.evt.made.up.v1",
        settings=load_settings().model_copy(update=settings),
        query=node,
    )


def _row(at: datetime, message_id: str, *, lane: str = "concord-ledger") -> str:
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{stamp} | STATUS | lane={lane} | concord_message={message_id} | text=made up"
    )


def _sent(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest_asyncio.fixture
async def bus() -> AsyncIterator[Any]:
    async with open_lane_bus(
        bus="inmemory", lane=None, kafka_bootstrap=None, root=None
    ) as opened:
        yield opened


async def _pass(
    ledger: _StoredLedger, concord: Concord, mode: str, at: datetime
) -> ModelConcordLedgerResult:
    handler = HandlerConcordLedger(ledger_opener=ledger.opened)
    return await handler.handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode(mode), now=at, settings=overrides(concord)
        )
    )


async def test_one_row_per_message_and_names_missing_ids_over_months(
    tmp_path: Path, bus: Any
) -> None:
    """Rows four months apart: every one is read back, in windows the query node answers."""
    clock = [NOW]
    node = _QueryNode(clock)
    ledger = _StoredLedger(tmp_path, node, bus)
    rows: list[dict[str, object]] = []
    concord = Concord(tmp_path, rows)
    for index, days in enumerate((0, 40, 130)):
        clock[0] = NOW + timedelta(days=days)
        rows.append(
            message(f"m{index}", "hello", created_at=_sent(clock[0] - timedelta(1)))
        )
        concord.set(rows)
        result = await _pass(ledger, concord, "record", clock[0])
        assert (result.status, result.recorded) == ("ok", (f"m{index}",))

    clock[0] = NOW + timedelta(days=200)
    node.requests.clear()
    again = await _pass(ledger, concord, "record", clock[0])
    checked = await _pass(ledger, concord, "check", clock[0])

    assert (again.status, again.recorded, again.error) == ("ok", (), "")
    assert (checked.status, checked.missing) == ("ok", ())
    assert len(ledger.rows()) == 3
    newest = NOW + timedelta(days=130)
    first = node.row_reads()[0]
    assert first.until == newest + timedelta(days=1)
    for read in node.row_reads():
        assert read.since is not None
        assert read.until is not None
        assert read.until - read.since <= timedelta(days=31)


async def test_names_missing_ids_without_a_window_read_when_nothing_is_recorded(
    bus: Any,
) -> None:
    node = _QueryNode([NOW])

    assert await _reader(node, bus).recorded_rows(NOW - timedelta(days=400)) == ()
    assert node.row_reads() == []


async def test_names_missing_ids_when_every_message_is_newer_than_the_newest_row(
    bus: Any,
) -> None:
    node = _QueryNode([NOW])
    node.add(_row(NOW - timedelta(days=5), "old"))

    assert await _reader(node, bus).recorded_rows(NOW) == ()
    assert node.row_reads() == []


async def test_names_missing_ids_reads_no_window_before_the_oldest_message(
    bus: Any,
) -> None:
    node = _QueryNode([NOW])
    node.add(_row(NOW - timedelta(days=90), "older"))
    node.add(_row(NOW, "newest"))
    oldest_sent = NOW - timedelta(days=40)

    rows = await _reader(node, bus).recorded_rows(oldest_sent)

    assert [r.split(" | ")[3] for r in rows] == ["concord_message=newest"]
    assert min(r.since for r in node.row_reads() if r.since) == oldest_sent - timedelta(
        days=1
    )


async def test_the_row_bound_counts_only_the_rows_of_this_node(bus: Any) -> None:
    node = _QueryNode([NOW])
    node.handler._rows_read_bound = 3
    for index in range(10):
        node.add(_row(NOW - timedelta(minutes=index + 1), f"x{index}", lane="other"))
    node.add(_row(NOW, "m1"))

    rows = await _reader(node, bus).recorded_rows(NOW - timedelta(hours=1))

    assert len(rows) == 1


async def test_a_row_bound_passed_by_this_nodes_own_rows_is_an_error(bus: Any) -> None:
    node = _QueryNode([NOW])
    node.handler._rows_read_bound = 3
    for index in range(4):
        node.add(_row(NOW - timedelta(minutes=index), f"m{index}"))

    with pytest.raises(ConcordLedgerUnreadableError):
        await _reader(node, bus).recorded_rows(NOW - timedelta(hours=1))


async def test_long_rows_are_read_in_smaller_pages(bus: Any) -> None:
    """Forty rows of forty thousand characters do not fit one answer of the query node."""
    node = _QueryNode([NOW])
    for index in range(40):
        node.add(_row(NOW - timedelta(minutes=index), f"m{index}") + "a " * 20000)

    rows = await _reader(node, bus).recorded_rows(NOW - timedelta(hours=1))

    assert len(rows) == 40
    sizes = [r.page_size for r in node.row_reads() if r.page_size]
    assert sizes[0] == 50
    assert min(sizes) < 50


async def test_a_row_too_big_for_any_page_is_an_error(bus: Any) -> None:
    node = _QueryNode([NOW])
    node.add(_row(NOW, "m1") + "a " * 600_000)

    with pytest.raises(ConcordLedgerUnreadableError):
        await _reader(node, bus).recorded_rows(NOW - timedelta(hours=1))


@pytest.mark.parametrize(
    "given",
    [
        {"ledger_window_days": 32},
        {"ledger_window_days": 0},
        {"ledger_clock_skew_seconds": -1},
    ],
)
async def test_names_missing_ids_or_refuses_a_window_setting_out_of_range(
    tmp_path: Path, bus: Any, given: dict[str, object]
) -> None:
    ledger = _StoredLedger(tmp_path, _QueryNode([NOW]), bus)
    concord = Concord(tmp_path, [])

    result = await HandlerConcordLedger(ledger_opener=ledger.opened).handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.CHECK,
            now=NOW,
            settings=overrides(concord, **given),
        )
    )

    assert (result.status, result.error) == (
        "failed",
        "unusable settings: ValidationError",
    )
