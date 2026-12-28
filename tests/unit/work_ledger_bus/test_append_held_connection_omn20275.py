# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One append reads on the connection that holds the ledger, and says where its time went (OMN-20275).

The serve opened a new connection for every read of one append, while it already held one, and its log line
carried one duration for all of it.
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from asyncpg.exceptions import (
    ConnectionDoesNotExistError,
    InternalClientError,
    UndefinedColumnError,
)

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.models.work_ledger_append import EnumLedgerAppendMode
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import database_flip
from omnimarket.nodes.node_work_ledger_append_effect.adapters.append_stage_times import (
    AppendStageTimes,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    PostgresLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendHost

pytestmark = pytest.mark.unit

WRITER = "developer"
DSN = "address-marker-not-for-any-log"
ROW_TEXT = "words-of-the-row-that-no-log-may-carry"


class _Database:
    """Committed rows, one advisory lock, and the faults a test asks for at a named statement."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, str]] = []
        self.opened: list[_Connection] = []
        self.lock = threading.Lock()
        self.down = False
        # (statement kind, what happens), consumed in order by the first statement of that kind
        self.faults: list[tuple[str, str]] = []

    async def connect(self, dsn: str) -> _Connection:
        if self.down:
            raise ConnectionRefusedError("the database is not there")
        conn = _Connection(self)
        self.opened.append(conn)
        return conn


class _Transaction:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn

    async def start(self) -> None:
        self.conn.statement("begin", "BEGIN")

    async def commit(self) -> None:
        self.conn.statement("commit", "COMMIT")
        self.conn.land()
        self.conn.statement("committed", "COMMIT reply")

    async def rollback(self) -> None:
        self.conn.statement("rollback", "ROLLBACK")
        self.conn.pending = []
        self.conn.release()


class _Connection:
    def __init__(self, db: _Database) -> None:
        self.db = db
        self.closed = False
        self.aborted = False
        self.holds_lock = False
        self.pending: list[tuple[int, str]] = []
        self.statements: list[tuple[str, str]] = []

    def statement(self, kind: str, sql: str) -> None:
        if self.closed:
            raise ConnectionDoesNotExistError("connection is closed")
        if self.aborted:
            raise AssertionError("a statement ran in an aborted transaction")
        self.statements.append((kind, sql))
        if self.db.faults and self.db.faults[0][0] == kind:
            _, what = self.db.faults.pop(0)
            if what == "drop-unnamed":
                # What asyncpg raised on a real server for a session ended between two statements.
                self.end()
                raise InternalClientError("another operation is in progress")
            if what == "drop":
                self.end()
                raise ConnectionDoesNotExistError("connection was closed mid-operation")
            self.aborted = True
            raise UndefinedColumnError("a statement fault")

    def is_closed(self) -> bool:
        return self.closed

    def transaction(self) -> _Transaction:
        return _Transaction(self)

    async def execute(self, sql: str, *args: object) -> None:
        self.statement("execute", sql)
        if "pg_advisory_xact_lock" in sql and args[0] == (
            "work-ledger-serve:rolling-work-ledger"
        ):
            assert self.db.lock.acquire(timeout=5)
            self.holds_lock = True

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "regexp_matches" in sql:
            self.statement("lookup", sql)
            after = 0 if "max(ledger_seq)" in sql else int(args[1])
            return [
                {"ledger_seq": s, "request_ids": re.findall(r" \| req=(\S+)", r)}
                for s, r in self.db.rows
                if s > after
            ][: args[2]]
        if "ANY($2::bigint[])" in sql:
            self.statement("lookup", sql)
            return [
                {"ledger_seq": s, "raw_row": r} for s, r in self.db.rows if s in args[1]
            ]
        if "raw_row LIKE $3" in sql:
            self.statement("lookup", sql)
            needle = str(args[2]).strip("%")
            return [
                {"ledger_seq": s, "raw_row": r} for s, r in self.db.rows if needle in r
            ]
        if "make_interval" in sql:
            self.statement("window", sql)
            return [{"raw_row": r} for _, r in self.db.rows]
        if "AS head" in sql:
            self.statement("head", sql)
            return [{"head": 0}]
        self.statement("history", sql)
        return []

    async def fetchval(self, sql: str, *args: object) -> int:
        self.statement("insert", sql)
        return max((s for s, _ in [*self.db.rows, *self.pending]), default=0)

    def land(self) -> None:
        self.db.rows.extend(self.pending)
        self.pending = []
        self.release()

    def release(self) -> None:
        if self.holds_lock:
            self.holds_lock = False
            self.db.lock.release()

    def end(self) -> None:
        self.pending = []
        self.closed = True
        self.release()

    async def close(self, timeout: float | None = None) -> None:
        self.end()


class _Judge:
    """Reads the window and the friction history, as the reducer's guards do for a row that reads state."""

    def __init__(self, store: PostgresLedgerStore) -> None:
        self.store = store

    def refusal(self, rows: str) -> str | None:
        self.store.window_text()
        self.store.has_friction_row("probe")
        return None


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> _Database:
    async def persist(conn: _Connection, result: Any, **kwargs: Any) -> int:
        conn.pending.append((result.row.ledger_seq, result.row.raw_row))
        return 1

    monkeypatch.setattr(database_flip, "persist_folded_row", persist)
    return _Database()


def _store(db: _Database) -> PostgresLedgerStore:
    return PostgresLedgerStore(
        DSN, latest_row_types=frozenset(), window_hours=24, connect=db.connect
    )


def _serve(db: _Database) -> HandlerWorkLedgerAppendEffect:
    store = _store(db)
    serve = database_serve_handler("ledger-host", (WRITER,), "operator")
    serve.bind_bus(store, _Judge(store), None)
    assert serve.mode is EnumLedgerAppendMode.BUS
    return serve


def _request() -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-23T12:00:00Z | STATUS | lane=probe | ticket=OMN-20275 | req={request_id} | {ROW_TEXT}",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


def _append(
    serve: HandlerWorkLedgerAppendEffect, request: ModelWorkLedgerAppendRequest
) -> ModelWorkLedgerAppendReceipt:
    return serve.handle(request, writer_principal=WRITER)


def _kinds(conn: _Connection) -> set[str]:
    return {kind for kind, _ in conn.statements}


def test_one_append_reads_judges_and_writes_on_the_one_held_connection(
    db: _Database,
) -> None:
    answer = _append(_serve(db), _request())

    assert answer.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert len(db.opened) == 1
    assert {"lookup", "window", "history", "insert", "commit"} <= _kinds(db.opened[0])


def test_nothing_of_one_rows_transaction_reaches_the_next(db: _Database) -> None:
    serve = _serve(db)
    db.faults = [("window", "fail")]
    with pytest.raises(UndefinedColumnError):
        _append(serve, _request())
    assert db.rows == []

    answer = _append(serve, _request())

    assert answer.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert [s for s, _ in db.rows] == [1]
    assert len(db.opened) == 2
    assert db.opened[0].closed
    assert not any(conn.holds_lock for conn in db.opened)


def test_the_next_append_logs_in_no_second_time_and_a_step_that_lands_nothing_frees_the_lock(
    db: _Database,
) -> None:
    """OMN-28167: a login for each command was 40% of the serve's time on a lab host."""
    serve = _serve(db)
    request = _request()

    assert _append(serve, request).status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert _append(serve, request).status is EnumWorkLedgerAppendStatus.DUPLICATE
    assert not db.opened[0].holds_lock
    assert _append(serve, _request()).status is EnumWorkLedgerAppendStatus.ACCEPTED

    assert [s for s, _ in db.rows] == [1, 2]
    assert len(db.opened) == 1


def test_a_connection_the_server_dropped_between_two_appends_is_opened_again(
    db: _Database,
) -> None:
    serve = _serve(db)
    _append(serve, _request())
    db.faults = [("begin", "drop")]

    assert _append(serve, _request()).status is EnumWorkLedgerAppendStatus.ACCEPTED

    db.opened[-1].end()
    assert _append(serve, _request()).status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert [s for s, _ in db.rows] == [1, 2, 3]
    assert len(db.opened) == 3


def test_the_held_reads_see_each_committed_row_whatever_the_database_default(
    db: _Database,
) -> None:
    _append(_serve(db), _request())

    sql = [s for _, s in db.opened[0].statements]
    isolation = sql.index("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    lock = next(i for i, s in enumerate(sql) if "pg_advisory_xact_lock" in s)
    assert isolation < lock


@pytest.mark.parametrize("at", ["lookup", "window", "history", "insert", "commit"])
def test_a_connection_that_drops_mid_append_is_reopened_once_and_the_row_lands_once(
    db: _Database, at: str, caplog: pytest.LogCaptureFixture
) -> None:
    serve = _serve(db)
    db.faults = [(at, "drop")]
    request = _request()

    with caplog.at_level(logging.WARNING):
        answer = _append(serve, request)

    assert answer.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert [s for s, _ in db.rows] == [1]
    assert len(db.opened) == 2
    dropped = [r for r in caplog.records if "connection dropped" in r.getMessage()]
    assert len(dropped) == 1
    assert str(request.request_id) in dropped[0].getMessage()


def test_a_drop_the_client_reports_as_its_own_protocol_error_is_still_a_drop(
    db: _Database,
) -> None:
    serve = _serve(db)
    db.faults = [("commit", "drop-unnamed")]

    answer = _append(serve, _request())

    assert answer.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert [s for s, _ in db.rows] == [1]
    assert len(db.opened) == 2


def test_a_commit_that_landed_and_lost_its_reply_is_answered_duplicate_not_written_twice(
    db: _Database,
) -> None:
    serve = _serve(db)
    db.faults = [("committed", "drop")]

    answer = _append(serve, _request())

    assert answer.status is EnumWorkLedgerAppendStatus.DUPLICATE
    assert answer.ledger_seq == 1
    assert [s for s, _ in db.rows] == [1]


def test_a_second_drop_asks_the_writer_again_and_writes_nothing(db: _Database) -> None:
    serve = _serve(db)
    db.faults = [("window", "drop"), ("window", "drop")]

    answer = _append(serve, _request())

    assert answer.status is EnumWorkLedgerAppendStatus.RETRY
    assert db.rows == []
    assert len(db.opened) == 2


def test_a_database_that_is_not_there_is_not_tried_twice(
    db: _Database, caplog: pytest.LogCaptureFixture
) -> None:
    serve = _serve(db)
    db.down = True

    with caplog.at_level(logging.WARNING):
        answer = _append(serve, _request())

    assert answer.status is EnumWorkLedgerAppendStatus.RETRY
    assert "connection dropped" not in caplog.text


def test_another_thread_never_reads_on_the_held_connection(db: _Database) -> None:
    store = _store(db)
    with store.exclusive():
        with ThreadPoolExecutor(1) as other:
            other.submit(store.head).result()
        assert len(db.opened) == 2
        assert "head" not in _kinds(db.opened[0])
        assert "head" in _kinds(db.opened[1])


# --- where the time went -------------------------------------------------------------------------------


class _PublishOnly:
    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        return None


def _host(serve: Any, **kwargs: Any) -> WorkLedgerAppendHost:
    return WorkLedgerAppendHost(
        cast(ProtocolLabRunBus, _PublishOnly()),
        serve,
        writer_principals=(WRITER,),
        operator_principal="operator",
        **kwargs,
    )


def test_stage_times_leave_out_the_stages_inside_them() -> None:
    ticks = iter([0.0, 1.0, 4.0, 10.0])
    times = AppendStageTimes(clock=lambda: next(ticks))

    with times.stage("judge"), times.stage("window"):
        pass

    assert times.milliseconds() == {"window": 3000, "judge": 7000}


async def test_the_completion_line_names_each_stage_and_no_row_or_address(
    db: _Database, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await _host(_serve(db))._append_and_publish(
            _request(), None, mirror=False, writer_principal=WRITER
        )

    line = next(r.getMessage() for r in caplog.records if " status=" in r.getMessage())
    assert "duration_ms=" in line
    assert "connections=1 reopened=0 stages_ms=" in line
    stages = dict(
        part.split(":") for part in line.rsplit("stages_ms=", 1)[1].split(",")
    )
    assert list(stages) == [
        "connect",
        "lock",
        "lookup",
        "window",
        "history",
        "judge",
        "insert",
        "commit",
        "hand_on",
    ]
    assert ROW_TEXT not in caplog.text
    assert "not-for-any-log" not in caplog.text


async def test_each_retry_of_a_mirrored_row_has_its_own_line(
    db: _Database, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve = _serve(db)
    db.down = True
    asked: list[int] = []
    handle = serve.handle

    def back_on_the_third_ask(
        request: ModelWorkLedgerAppendRequest, *, writer_principal: str | None = None
    ) -> ModelWorkLedgerAppendReceipt:
        asked.append(1)
        db.down = len(asked) < 3
        return handle(request, writer_principal=writer_principal)

    monkeypatch.setattr(serve, "handle", back_on_the_third_ask)
    request = _request()

    with caplog.at_level(logging.INFO):
        await _host(serve, mirror_retry_poll_s=0.01)._append_and_publish(
            request, None, mirror=True, writer_principal=WRITER
        )

    retries = [
        r.getMessage()
        for r in caplog.records
        if "got a retry receipt" in r.getMessage()
    ]
    assert [line.split("attempt ")[1].split(",")[0] for line in retries] == ["1", "2"]
    assert all(str(request.request_id) in line for line in retries)
    assert ROW_TEXT not in caplog.text
