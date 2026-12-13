# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One window read in flight per declared reader name (OMN-27273).

The query node answers every window read on one topic, so a caller that sent the same read again
while its first was still being read stacked identical reads in front of the point queries.

* two identical window reads from one reader, the first still in flight, read the store once and
  the second is a typed ``reader_busy`` refusal naming the reader and the age of the read in flight;
* a different reader is not blocked by it;
* the refusal is logged with the reader and the age as fields;
* once the first read has answered, the same reader reads again.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerReaderBusyRefusal,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 13, 9, 0, 0, tzinfo=UTC)
SINCE = datetime(2026, 12, 13, 8, 0, 0, tzinfo=UTC)
LOGGER = (
    "omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query"
)


class _Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value


class _BlockingReader(InMemoryWorkLedgerQueryReader):
    """Blocks its first window read until released; later reads pass."""

    def __init__(self) -> None:
        super().__init__(now=lambda: NOW)
        self.window_reads = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.window_reads += 1
        if self.window_reads == 1:
            self.entered.set()
            assert self.release.wait(timeout=10)
        return super().read_rows(since=since, until=until)


def _rows(reader: str | None) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest(
        correlation_id=uuid4(),
        query=EnumWorkLedgerQueryKind.ROWS,
        since=SINCE,
        reader=reader,
    )


class _InFlight:
    """The first window read of reader ``name``, held in flight on a thread."""

    def __init__(self, name: str) -> None:
        self.clock = _Clock()
        self.store = _BlockingReader()
        self.node = HandlerWorkLedgerQuery(
            reader=self.store, now=lambda: NOW, monotonic=self.clock
        )
        self.answer: ModelWorkLedgerQueryResult | None = None
        self.thread = threading.Thread(target=self._run, args=(name,))
        self.thread.start()
        assert self.store.entered.wait(timeout=10)

    def _run(self, name: str) -> None:
        self.answer = self.node.handle(_rows(name))

    def finish(self) -> ModelWorkLedgerQueryResult:
        self.store.release.set()
        self.thread.join(timeout=10)
        assert self.answer is not None
        return self.answer


def test_second_identical_read_from_one_reader_is_not_queued() -> None:
    flight = _InFlight("reader-a")
    flight.clock.value += 2.5
    second = flight.node.handle(_rows("reader-a"))
    assert second.status == "refused"
    assert isinstance(second.refusal, ModelWorkLedgerReaderBusyRefusal)
    assert second.refusal.code == "reader_busy"
    assert second.refusal.retryable is True
    assert second.refusal.reader == "reader-a"
    assert second.refusal.in_flight_age_seconds == pytest.approx(2.5)
    assert flight.store.window_reads == 1
    assert flight.finish().status == "ok"


def test_different_reader_is_not_blocked() -> None:
    flight = _InFlight("reader-a")
    other = flight.node.handle(_rows("reader-b"))
    assert other.status == "ok"
    assert other.refusal is None
    assert flight.store.window_reads == 2
    flight.finish()


def test_unnamed_caller_has_no_cap() -> None:
    flight = _InFlight("reader-a")
    assert flight.node.handle(_rows(None)).status == "ok"
    flight.finish()


def test_busy_refusal_is_logged_with_reader_and_age(
    caplog: pytest.LogCaptureFixture,
) -> None:
    flight = _InFlight("reader-a")
    flight.clock.value += 4.0
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        flight.node.handle(_rows("reader-a"))
    busy = [r for r in caplog.records if "reader_busy" in r.getMessage()]
    assert len(busy) == 1
    assert busy[0].levelno == logging.WARNING
    assert busy[0].reader == "reader-a"
    assert busy[0].in_flight_age_seconds == pytest.approx(4.0)
    flight.finish()


def test_reader_reads_again_once_the_first_read_answered() -> None:
    flight = _InFlight("reader-a")
    assert flight.finish().status == "ok"
    again = flight.node.handle(_rows("reader-a"))
    assert again.status == "ok"
    assert again.refusal is None


def test_failed_read_frees_the_slot() -> None:
    class _Failing(InMemoryWorkLedgerQueryReader):
        fail = True

        def read_rows(
            self, *, since: datetime | None, until: datetime
        ) -> tuple[ModelWorkLedgerRowRecord, ...]:
            if self.fail:
                raise RuntimeError("boom")
            return super().read_rows(since=since, until=until)

    store = _Failing(now=lambda: NOW)
    node = HandlerWorkLedgerQuery(reader=store, now=lambda: NOW)
    assert node.handle(_rows("reader-a")).status == "error"
    store.fail = False
    assert node.handle(_rows("reader-a")).status == "ok"


def test_reader_name_rides_the_wire_request() -> None:
    from omnimarket.models.model_point_query import ModelPointQuery
    from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
        _request,
    )

    named = _request(ModelPointQuery(query="rows", reader="reader-a"), "c-1")
    assert named["reader"] == "reader-a"
    assert "reader" not in _request(ModelPointQuery(query="rows"), "c-2")
    ModelWorkLedgerQueryRequest.model_validate(
        {**named, "correlation_id": str(uuid4())}
    )
