# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28366: a row leaves a table only under a stored limit and after its encrypted copy reads back equal.

The keep window of each table comes from the settings store. With none set, nothing is removed and the run says so.
A removal with no archive, or whose archive does not read back equal, is rolled back. A store that cannot be read and
a scheduled run with no database address are errors. A table over its stored size raises a growth alarm.
"""

from __future__ import annotations

import datetime as dt
import gzip
import importlib
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_retention_cleanup as mod,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_cleanup import (
    EnumCleanupStatus,
    NodeRetentionCleanup,
    RetentionCleanupRequest,
    failed_entries,
)

pytestmark = pytest.mark.unit

psycopg2 = importlib.import_module("psycopg2")
pyrage = importlib.import_module("pyrage")

_TABLE = "omninode_internal.consumer_flow_windows"
_ROWS = ['{"projection_cursor": 1}', '{"projection_cursor": 2}']
_KEY = pyrage.x25519.Identity.generate()


class _Cursor:
    def __init__(self, conn: _Connection) -> None:
        self._conn = conn
        self.rowcount = 0
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        text = str(query)
        self._conn.log.append(text)
        if "DELETE" in text:
            rows = self._conn.pending.pop(0) if self._conn.pending else []
            self.rowcount = len(rows)
            self._rows = [(row,) for row in rows]
        elif "pg_total_relation_size" in text:
            self._rows = [(self._conn.size,)]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...]:
        return self._rows[0] if self._rows else (0,)


class _Connection:
    def __init__(self, *, size: int = 0) -> None:
        self.log: list[str] = []
        self.pending: list[list[str]] = [list(_ROWS)]
        self.size = size
        self.autocommit = True

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def commit(self) -> None:
        self.log.append("COMMIT")

    def rollback(self) -> None:
        self.log.append("ROLLBACK")

    def close(self) -> None:
        return None

    @property
    def committed_delete(self) -> bool:
        """Some DELETE was followed by a COMMIT before any ROLLBACK."""
        open_delete = False
        for entry in self.log:
            if "DELETE" in entry:
                open_delete = True
            elif entry == "ROLLBACK":
                open_delete = False
            elif entry == "COMMIT" and open_delete:
                return True
        return False


def _wire(
    monkeypatch: pytest.MonkeyPatch,
    limits: dict[str, dict[str, Any]],
    conn: _Connection,
) -> None:
    monkeypatch.setattr(psycopg2, "connect", lambda *_a, **_k: conn)
    monkeypatch.setattr(
        mod,
        "read_table_limits",
        lambda: {k: mod.ModelTableLimit(**v) for k, v in limits.items()},
        raising=False,
    )
    archive = importlib.import_module(
        "omnimarket.nodes.node_retention_cleanup.handlers.removed_rows_archive"
    )
    monkeypatch.setattr(archive, "resolve_archive_identity", lambda _ref: str(_KEY))


def _limit(folder: Path, **extra: Any) -> dict[str, Any]:
    return {
        "keep_days": 7,
        "archive_dir": str(folder),
        "archive_recipient": str(_KEY.to_public()),
        "archive_identity_ref": "a-declared-reference",
        **extra,
    }


def _run() -> Any:
    return NodeRetentionCleanup().handle(
        RetentionCleanupRequest(db_url="postgresql://stand-in")
    )


def test_no_stored_limit_removes_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {}, conn)
    with caplog.at_level(logging.WARNING):
        result = _run()
    assert not any("DELETE" in entry for entry in conn.log)
    assert result.total_deleted == 0
    assert "no limit set" in result.message
    assert _TABLE in caplog.text


def test_a_limit_with_no_archive_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {_TABLE: {"keep_days": 7}}, conn)
    result = _run()
    assert not any("DELETE" in entry for entry in conn.log)
    assert result.status == EnumCleanupStatus.ERROR
    assert {"name": _TABLE, "status": "error"} in failed_entries(result)


def test_removed_rows_are_in_an_encrypted_archive_before_the_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {_TABLE: _limit(tmp_path)}, conn)
    held_at_commit: list[int] = []
    commit = conn.commit

    def _commit() -> None:
        held_at_commit.append(len(list(tmp_path.rglob("*.jsonl.gz.age"))))
        commit()

    monkeypatch.setattr(conn, "commit", _commit)
    result = _run()
    assert result.status == EnumCleanupStatus.OK
    assert result.total_deleted == 2
    assert held_at_commit == [1]
    (stored,) = tmp_path.rglob("*.jsonl.gz.age")
    plain = gzip.decompress(pyrage.decrypt(stored.read_bytes(), [_KEY]))
    assert plain.decode().splitlines() == _ROWS


def test_an_archive_that_reads_back_different_rolls_the_removal_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {_TABLE: _limit(tmp_path)}, conn)
    live = importlib.import_module("omnimarket.topic_archive.live")
    other = pyrage.encrypt(gzip.compress(b"other"), [_KEY.to_public()])
    monkeypatch.setattr(live.LocalDirArchiveSink, "get", lambda *_: other)
    result = _run()
    assert not conn.committed_delete
    assert result.total_deleted == 0
    assert result.status == EnumCleanupStatus.ERROR


def test_a_missing_archive_folder_removes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {_TABLE: _limit(tmp_path / "not-mounted")}, conn)
    result = _run()
    assert not any("DELETE" in entry for entry in conn.log)
    assert result.status == EnumCleanupStatus.ERROR
    assert not (tmp_path / "not-mounted").exists()


def test_a_store_that_cannot_be_read_is_an_error_and_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Connection()
    _wire(monkeypatch, {}, conn)

    def _unreadable() -> None:
        raise TimeoutError("no answer")

    monkeypatch.setattr(mod, "read_table_limits", _unreadable, raising=False)
    result = _run()
    assert conn.log == []
    assert result.status == EnumCleanupStatus.ERROR
    assert "settings" in result.message


def test_a_scheduled_run_with_no_database_address_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OMNIDASH_ANALYTICS_DB_URL", raising=False)
    result = NodeRetentionCleanup().handle(
        ModelRuntimeTick(
            now=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            correlation_id=uuid4(),
            scheduler_id="test",
            tick_interval_ms=1000,
        )
    )
    assert result is not None
    assert result.status == EnumCleanupStatus.ERROR
    assert "OMNIDASH_ANALYTICS_DB_URL" in result.message


def test_a_table_over_its_stored_size_raises_the_growth_alarm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Connection(size=2000)
    _wire(monkeypatch, {"public.event_ledger": {"max_bytes": 1000}}, conn)
    result = _run()
    assert not any("DELETE" in entry for entry in conn.log)
    assert result.status == EnumCleanupStatus.ERROR
    assert {
        "name": "public.event_ledger",
        "status": "grown_past_limit",
    } in failed_entries(result)


class _Store:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self._record = record

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == "node_retention_cleanup"
        return self._record


def _store(monkeypatch: pytest.MonkeyPatch, store: object) -> Any:
    limits = importlib.import_module(
        "omnimarket.nodes.node_retention_cleanup.handlers.table_limits"
    )
    monkeypatch.setattr(
        limits.declared_source,
        "resolve_process_overlay_store",
        lambda: (store, {}),
    )
    return limits


def test_the_limits_are_the_stored_record(monkeypatch: pytest.MonkeyPatch) -> None:
    record = {"document": {"table_limits": {_TABLE: {"keep_days": 30}}}}
    limits = _store(monkeypatch, _Store(record)).read_table_limits()
    assert limits[_TABLE].keep_days == 30


def test_a_store_with_no_record_sets_no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _store(monkeypatch, _Store(None)).read_table_limits() == {}


def test_a_process_with_no_store_cannot_read_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits = _store(monkeypatch, None)
    with pytest.raises(limits.TableLimitsUnreadableError):
        limits.read_table_limits()
