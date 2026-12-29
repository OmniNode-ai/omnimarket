# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query node gives each caller a share of its workers and held copies (OMN-24239).

One lane reading single tickets over long windows, up to six at a time, filled the node: every
request slot and connection served that lane, and its windows pushed other callers' held copies out.
A caller is the lane named in the request's ``sender`` (``reader:<name>@<lane>``), else the whole
sender.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerParity,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query_expiry import (
    HandlerWorkLedgerQueryExpiry,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_read_cache import (
    HeldRead,
    ReadCache,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    ModelRowsWindowCacheSettings,
    RowsWindowCache,
    WindowSnapshot,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)
SINCE = NOW - timedelta(hours=6)
FLOOD = "flood"


def _ask(sender: str, **fields: object) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "query": EnumWorkLedgerQueryKind.ROWS,
            "since": SINCE,
            "sender": sender,
            **fields,
        }
    )


class _Store:
    """A fake database: statements of the flooding caller's threads block until released."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.blocked = threading.Semaphore(0)

    def connect(self, dsn: str) -> _Conn:
        return _Conn(self)


class _Cursor:
    def __init__(self, store: _Store) -> None:
        self._store = store
        self._sql = ""

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: tuple[object, ...]) -> None:
        self._sql = str(query)
        if threading.current_thread().name.startswith(FLOOD):
            self._store.blocked.release()
            self._store.release.wait(timeout=20)

    def fetchall(self) -> list[tuple[Any, ...]]:
        if "count(*)" in self._sql:
            return [(0,)]
        if "max(" in self._sql or "min(" in self._sql:
            return [(None, None)]
        return []


class _Conn:
    closed = False

    def __init__(self, store: _Store) -> None:
        self._store = store

    def cursor(self) -> _Cursor:
        return _Cursor(self._store)

    def close(self) -> None:
        self.closed = True


def test_ledger_query_caller_share_second_caller_is_answered_during_a_flood(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://unused")
    monkeypatch.setattr(
        "omnimarket.projection.postgres_read_database.connect_read_only", store.connect
    )
    node = HandlerWorkLedgerQueryExpiry(now=lambda: NOW)
    pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix=FLOOD)
    try:
        flood: list[Future[ModelWorkLedgerQueryResult | None]] = [
            pool.submit(
                node.handle,
                # six reader names, one lane: one caller
                _ask(f"reader:r{n}@lane-flood", ticket=f"OMN-{n + 1}"),
            )
            for n in range(6)
        ]
        # every flooding request is by now either holding a connection or answered
        deadline = threading.Event()
        for _ in range(200):
            held = 0
            while store.blocked.acquire(blocking=False):
                held += 1
            done, _pending = wait(flood, timeout=0.05)
            if len(done) + held >= 6:
                break
            deadline.wait(0.01)

        second = node.handle(_ask("reader:board@lane-second"))

        assert second is not None
        assert second.status != "error", second.error
        refused = [f.result() for f in flood if f.done()]
        assert len(refused) == 4
        for answer in refused:
            assert answer is not None
            assert answer.status == "error"
            assert (answer.error or "").startswith("caller_share_exceeded")
    finally:
        store.release.set()
        pool.shutdown(wait=True)

    # the share is given back when a read ends: the flooding lane is served again
    again = node.handle(_ask("reader:r0@lane-flood", ticket="OMN-1"))
    assert again is not None
    assert again.status != "error", again.error


class _CountingReader(InMemoryWorkLedgerQueryReader):
    def __init__(self, *, now: Callable[[], datetime]) -> None:
        super().__init__(now=now)
        self.window_reads = 0

    def read_rows(self, *, since: datetime | None, until: datetime) -> Any:
        self.window_reads += 1
        return super().read_rows(since=since, until=until)


class _BlockingWindowReader(InMemoryWorkLedgerQueryReader):
    """The window reads of the flooding caller's threads block until released."""

    def __init__(self, *, now: Callable[[], datetime]) -> None:
        super().__init__(now=now)
        self.release = threading.Event()
        self.blocked = threading.Semaphore(0)

    def read_rows_matching(self, **kwargs: Any) -> Any:
        if threading.current_thread().name.startswith(FLOOD):
            self.blocked.release()
            self.release.wait(timeout=20)
        return super().read_rows_matching(**kwargs)


def test_ledger_query_caller_share_counts_window_digest_and_repo_rows() -> None:
    reader = _BlockingWindowReader(now=lambda: NOW)
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    kinds: tuple[dict[str, object], ...] = (
        {"query": EnumWorkLedgerQueryKind.WINDOW_DIGEST},
        {"query": EnumWorkLedgerQueryKind.REPO_ROWS, "repo": "omnimarket"},
    )
    pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix=FLOOD)
    try:
        flood = [
            pool.submit(node.handle, _ask("reader:r0@lane-flood", **kinds[n % 2]))
            for n in range(6)
        ]
        # every flooding read is by now either inside the reader or answered
        held = 0
        for _ in range(200):
            while reader.blocked.acquire(blocking=False):
                held += 1
            done, _pending = wait(flood, timeout=0.05)
            if len(done) + held >= 6:
                break

        second = [node.handle(_ask("reader:board@lane-second", **k)) for k in kinds]

        assert held == 2
        refused = [f.result() for f in flood if f.done()]
        assert len(refused) == 4
        for answer in refused:
            assert (answer.error or "").startswith("caller_share_exceeded")
        for answer in second:
            assert answer.status != "error", answer.error
    finally:
        reader.release.set()
        pool.shutdown(wait=True)


def _node(*, max_windows: int, max_read_windows: int) -> tuple[Any, ...]:
    reader = _CountingReader(now=lambda: NOW)
    for minute in range(12):
        row = f"2026-12-13T10:{minute:02d}:00Z | STATUS | lane=lane-a | scenario=r{minute} | green"
        assert reader.ingest({"row_id": f"row-{minute}", "raw_row": row})
    cache = RowsWindowCache(
        ModelRowsWindowCacheSettings(
            ttl_seconds=60,
            max_windows=max_windows,
            max_read_windows=max_read_windows,
        ),
        clock=lambda: 0.0,
    )
    node = HandlerWorkLedgerQuery(
        reader=reader, rows_window_cache=cache, now=lambda: NOW
    )
    return node, reader, cache


def test_ledger_query_caller_share_flood_keeps_another_callers_held_read() -> None:
    node, reader, _cache = _node(max_windows=2, max_read_windows=2)
    whole: dict[str, object] = {"kinds": ("STATUS",), "full": True}
    first = node.handle(_ask("lane-second", **whole))
    assert first.status != "error", first.error
    for n in range(5):
        answer = node.handle(_ask("lane-flood", full=True, principal=f"p{n}"))
        assert answer.status != "error", answer.error
    reads = reader.window_reads

    node.handle(_ask("lane-second", **whole))

    assert reader.window_reads == reads


def test_ledger_query_caller_share_flood_keeps_another_callers_held_page() -> None:
    node, _reader, cache = _node(max_windows=2, max_read_windows=16)
    paged: dict[str, object] = {"kinds": ("STATUS",), "page_size": 2}
    first = node.handle(_ask("lane-second", **paged))
    assert first.next_cursor is not None, first.error
    for n in range(5):
        node.handle(_ask("lane-flood", page_size=2, lanes=("lane-a", f"l{n}")))
    hits = cache.hits

    second = node.handle(_ask("lane-second", cursor=first.next_cursor, **paged))

    assert second.status != "error", second.error
    assert cache.hits == hits + 1


def _snapshot(rows_read: int) -> WindowSnapshot:
    return WindowSnapshot(
        ordered=(),
        rows_read=rows_read,
        newest_row_ts=None,
        newest_projected_at=None,
        parity=ModelWorkLedgerParity(status="exact", days=()),
    )


def test_ledger_query_caller_share_expired_rows_window_forgets_owner() -> None:
    """An expired RowsWindowCache get forgets the owner, so later puts evict cleanly."""
    clock = [1000.0]
    cache = RowsWindowCache(
        ModelRowsWindowCacheSettings(ttl_seconds=60, max_windows=2, max_read_windows=2),
        clock=lambda: clock[0],
    )
    cache.put(("first",), _snapshot(1), "lane-a")
    clock[0] += 61.0
    assert cache.get(("first",)) is None
    cache.put(("second",), _snapshot(2), "lane-a")
    cache.put(("third",), _snapshot(3), "lane-a")
    cache.put(("fourth",), _snapshot(4), "lane-a")
    assert cache.get(("second",)) is None
    assert cache.get(("third",)) is not None
    assert cache.get(("fourth",)) is not None


def test_ledger_query_caller_share_expired_read_forgets_owner() -> None:
    """An expired ReadCache get forgets the owner, so later puts evict cleanly."""
    clock = [1000.0]
    cache = ReadCache(
        ModelRowsWindowCacheSettings(ttl_seconds=60, max_windows=2, max_read_windows=2),
        clock=lambda: clock[0],
    )
    held = HeldRead.build(
        since=None,
        until=NOW,
        parsed=[],
        record_ts=[],
        newest_row_ts=None,
        newest_projected_at=None,
    )
    assert held is not None
    cache.put(("first",), held, "lane-a")
    clock[0] += 61.0
    assert cache.get(("first",)) is None
    cache.put(("second",), held, "lane-a")
    cache.put(("third",), held, "lane-a")
    cache.put(("fourth",), held, "lane-a")
    assert cache.get(("second",)) is None
    assert cache.get(("third",)) is not None
    assert cache.get(("fourth",)) is not None


@pytest.mark.parametrize("share", [0, 4, 5, True, "2"])
def test_ledger_query_caller_share_must_leave_a_worker_free(
    tmp_path: Path, share: object
) -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    contract["work_ledger_query"]["caller_share"]["max_reads_in_flight"] = share
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract))

    node = HandlerWorkLedgerQuery(
        contract_path=path, reader=InMemoryWorkLedgerQueryReader(now=lambda: NOW)
    )

    with pytest.raises(ValueError, match="caller_share"):
        node.handle(_ask("lane-a"))
