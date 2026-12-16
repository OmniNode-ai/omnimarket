# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One slow window scan must not delay a concurrent point read (OMN-27462).

The query node served one request at a time on one connection, so a whole-window scan queued every
point read behind it (push guard, duplicate guard, boot guard timeouts). The contract now declares a
bounded number of requests in flight and the reader leases one connection per in-flight request; a
request over the bound is refused with a named reason, never queued without limit.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_reader as reader_module,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ModelWorkLedgerQuerySource,
    PostgresWorkLedgerQueryReader,
    WorkLedgerReadError,
    load_reader_concurrency,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
SOURCE = ModelWorkLedgerQuerySource(
    relation="omninode_internal.work_ledger_rows",
    state_relation="omninode_internal.work_ledger_state",
    dsn_env="OMNINODE_INTERNAL_DB_URL",
    parity_receipt_lane="work-ledger-parity",
    binding_ref="omninode_runtime_service",
)
NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: tuple[object, ...]) -> None:
        # A libpq connection runs one statement at a time: a second thread waits on the first.
        with self._conn.statement_lock:
            if "row_ts >= %s" in str(query) or "ORDER BY row_ts, projected_at" in str(
                query
            ):
                self._conn.owner.scan_started.set()
                self._conn.owner.release_scan.wait(timeout=10)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class _Conn:
    closed = False

    def __init__(self, owner: _Factory) -> None:
        self.owner = owner
        self.statement_lock = threading.Lock()

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def close(self) -> None:
        self.closed = True


class _Factory:
    def __init__(self) -> None:
        self.scan_started = threading.Event()
        self.release_scan = threading.Event()
        self.opened = 0

    def __call__(self, dsn: str) -> _Conn:
        self.opened += 1
        return _Conn(self)


def _reader(
    monkeypatch: pytest.MonkeyPatch, factory: _Factory, **kwargs: Any
) -> PostgresWorkLedgerQueryReader:
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://unused")
    monkeypatch.setattr(
        "omnimarket.projection.postgres_read_database.connect_read_only", factory
    )
    return PostgresWorkLedgerQueryReader(SOURCE, **kwargs)


def test_ledger_slow_scan_does_not_delay_point_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _Factory()
    reader = _reader(monkeypatch, factory, max_connections=2, acquire_timeout_s=2.0)
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        scan = pool.submit(reader.read_rows, since=None, until=NOW)
        assert factory.scan_started.wait(timeout=5)
        started = time.monotonic()
        point = pool.submit(
            reader._query, "SELECT 1 FROM {relation} WHERE row_id = %s", ("x",)
        )
        assert point.result(timeout=3) == []
        assert time.monotonic() - started < 2
        assert not scan.done()
    finally:
        factory.release_scan.set()
        pool.shutdown(wait=True)
        reader.close()


def test_ledger_read_over_declared_concurrency_refused_with_named_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _Factory()
    reader = _reader(monkeypatch, factory, max_connections=1, acquire_timeout_s=0.2)
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        scan = pool.submit(reader.read_rows, since=None, until=NOW)
        assert factory.scan_started.wait(timeout=5)
        with pytest.raises(WorkLedgerReadError, match="reader_concurrency_exceeded"):
            reader._query("SELECT 1 FROM {relation}", ())
        assert not scan.done()
    finally:
        factory.release_scan.set()
        pool.shutdown(wait=True)
        reader.close()


def test_ledger_connections_never_exceed_declared_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _Factory()
    factory.release_scan.set()
    reader = _reader(monkeypatch, factory, max_connections=3, acquire_timeout_s=5.0)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [
            pool.submit(reader._query, "SELECT 1 FROM {relation}", ())
            for _ in range(40)
        ]:
            future.result(timeout=10)
    assert factory.opened <= 3
    reader.close()


def test_ledger_contract_declares_bounded_concurrency() -> None:
    declared = load_reader_concurrency(CONTRACT)
    assert 2 <= declared.max_in_flight_records <= 64
    assert declared.acquire_timeout_seconds > 0


def test_ledger_contract_refuses_unbounded_concurrency(tmp_path: Path) -> None:
    bad = tmp_path / "contract.yaml"
    bad.write_text(
        "consume_concurrency:\n  max_in_flight_records: 65\n"
        "work_ledger_query:\n  reader_acquire_timeout_seconds: 2\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="max_in_flight_records"):
        load_reader_concurrency(bad)
    assert reader_module is not None
