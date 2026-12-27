# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28618: the sweep answers table sizes, and a cleanup with no database raises a named alarm."""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_consumer_flow_prune_effect.handlers.handler_consumer_flow_prune import (
    HandlerConsumerFlowPrune,
)
from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    DatabaseSweepRequest,
    NodeDatabaseSweep,
)
from omnimarket.nodes.node_dead_letter_prune_effect.handlers.handler_dead_letter_prune import (
    HandlerDeadLetterPrune,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_cleanup import (
    NodeRetentionCleanup,
    RetentionCleanupRequest,
    contract_schedule,
    raise_alarm,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_CONTRACT = _NODES / "node_database_sweep" / "contract.yaml"
_NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.UTC)
_ENV = ("OMNIDASH_ANALYTICS_DB_URL", "OMNINODE_INTERNAL_DB_URL")
_ALARM = "retention-cleanup-database-unbound"


class _Cursor:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: str, params: object = None) -> None:
        self.conn.statements.append(str(statement))

    def fetchall(self) -> list[tuple[str, str, int, int, int]]:
        return [("public", "agent_actions", 8192, 4096, 2048)]


class _Connection:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.readonly = False
        self.closed = False

    def set_session(self, *, readonly: bool) -> None:
        self.readonly = readonly

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def close(self) -> None:
        self.closed = True


def _tick(now: dt.datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def _declared() -> dict[str, Any]:
    block: dict[str, Any] = yaml.safe_load(_CONTRACT.read_text())["table_size_read"]
    return block


def _bind(monkeypatch: pytest.MonkeyPatch) -> list[_Connection]:
    for name in _ENV:
        monkeypatch.setenv(name, f"postgresql://reader@db.invalid/{name.lower()}")
    opened: list[_Connection] = []
    return opened


def _sweep(opened: list[_Connection]) -> NodeDatabaseSweep:
    def connect(_dsn: str) -> _Connection:
        opened.append(_Connection())
        return opened[-1]

    return NodeDatabaseSweep(size_connect=connect)


def test_sweep_answers_table_index_and_overflow_sizes_per_declared_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = _bind(monkeypatch)
    result = _sweep(opened).handle(DatabaseSweepRequest(table_sizes=True))

    declared = [entry["name"] for entry in _declared()["databases"]]
    assert len(declared) >= 2
    assert [d.database for d in result.table_size_results] == declared
    for database in result.table_size_results:
        (table,) = database.tables
        assert (table.schema_name, table.table_name) == ("public", "agent_actions")
        assert (table.table_bytes, table.index_bytes, table.overflow_bytes) == (
            8192,
            4096,
            2048,
        )
        assert table.total_bytes == 14336
    assert result.status == "healthy"
    for conn in opened:
        assert conn.readonly
        assert conn.closed
        assert not any(
            word in statement.upper()
            for statement in conn.statements
            for word in ("DELETE", "TRUNCATE", "DROP ", "UPDATE ", "VACUUM")
        )


def test_an_unbound_database_is_alarmed_and_never_answers_zero_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    result = _sweep([]).handle(DatabaseSweepRequest(table_sizes=True))

    assert result.status == "error"
    assert result.table_size_results
    for database in result.table_size_results:
        assert database.alarm == "database-sweep-database-unbound"
        assert database.tables == []


def test_sizes_run_on_the_runtime_tick_once_per_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = _bind(monkeypatch)
    sweep = _sweep(opened)
    interval = _declared()["run_interval_seconds"]
    contract = yaml.safe_load(_CONTRACT.read_text())

    first = sweep.handle(_tick(_NOW))
    skipped = sweep.handle(_tick(_NOW + dt.timedelta(seconds=interval - 1)))
    threaded = asyncio.run(
        sweep.handle_async(_tick(_NOW + dt.timedelta(seconds=interval)))
    )

    assert first is not None
    assert first.table_size_results
    assert skipped is None
    assert threaded is not None
    assert (
        "onex.intent.platform.runtime-tick.v1"
        in (contract["event_bus"]["subscribe_topics"])
    )


class _Publisher:
    def __init__(self) -> None:
        self.payloads: list[Any] = []

    def publish(self, *, payload: Any, **_kwargs: object) -> bool:
        self.payloads.append(payload)
        return True


@pytest.mark.parametrize("address", ["", "   ", "${OMNIDASH_ANALYTICS_DB_URL}"])
def test_cleanup_with_no_database_address_raises_the_named_alarm(
    address: str,
) -> None:
    result = NodeRetentionCleanup().handle(RetentionCleanupRequest(db_url=address))

    assert result.status.value == "error"
    assert result.alarm == _ALARM
    publisher = _Publisher()
    raise_alarm(result, publisher)
    assert publisher.payloads[0]["alarm"] == _ALARM


def test_scheduled_cleanup_with_no_database_raises_the_named_alarm(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(contract_schedule().database_url_env, raising=False)
    result = NodeRetentionCleanup().handle(_tick(_NOW))

    assert result is not None
    assert result.alarm == _ALARM
    assert f"ALARM {_ALARM}" in caplog.text


def test_files_only_run_takes_no_database_and_raises_no_alarm(tmp_path: Path) -> None:
    """The host timer unit unsets the database variable on purpose."""
    result = NodeRetentionCleanup().handle(
        RetentionCleanupRequest(include_files=True, file_entries=[], dry_run=True)
    )

    assert result.status.value == "dry_run"
    assert result.alarm == ""


@pytest.mark.parametrize(
    ("handler", "alarm"),
    [
        (HandlerConsumerFlowPrune, "consumer-flow-prune-binding-unbound"),
        (HandlerDeadLetterPrune, "dead-letter-prune-binding-unbound"),
    ],
)
def test_scheduled_prune_with_no_binding_raises_the_named_alarm(
    handler: type[HandlerConsumerFlowPrune] | type[HandlerDeadLetterPrune],
    alarm: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_OVERLAY_PATH", raising=False)
    result = handler().handle(_tick(_NOW))

    assert result is not None
    assert result.alarm == alarm
    assert f"ALARM {alarm}" in caplog.text
