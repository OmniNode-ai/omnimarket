# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28340: the sweep answers the declared record keys of the ledgers.

The read is declared in the contract's ``record_key_read`` block and answers
booleans and counts only — never a row value. The unit suite pins the declared
triples, the unbound alarm, the command over the in-memory bus, the queries the
reader asks, and the status mapping; the real-database branches live in the
integration suite.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_database_sweep.handlers import (
    handler_database_sweep as sweep_module,
)
from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    DatabaseSweepRequest,
    ModelRecordKeyReading,
    ModelRecordKeysRead,
    NodeDatabaseSweep,
    read_declared_record_keys,
)
from tests.nodes.node_database_sweep.test_table_sizes_and_unbound_alarm_omn28167 import (
    _over_bus,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_CONTRACT = _NODES / "node_database_sweep" / "contract.yaml"
_ENV = "OMNIBASE_INFRA_DB_URL"
_ALARM = "database-sweep-database-unbound"

_DECLARED_TRIPLES = [
    ("event_ledger", "uk_event_ledger_kafka_record", "event_value"),
    (
        "validation_event_ledger",
        "uk_validation_ledger_kafka_record",
        "envelope_hash",
    ),
]

_COUNT_VALIDATION = (
    'SELECT count(*) FROM "public"."validation_event_ledger" '
    'WHERE "envelope_hash" IS NULL OR "envelope_hash" = \'\''
)


class _Cursor:
    """Answers the reader's queries in call order.

    The reading walks two declared keys; the second key's column is text (its
    empty rows are counted) and the first's is not text and NOT NULL (no scan).
    """

    _ANSWERS: list[tuple[bool | int, ...]] = [
        (True,),  # event_ledger: the unique index exists and is valid
        (True, False),  # event_value: NOT NULL, not text
        (True,),  # validation_event_ledger: the unique index exists and is valid
        (True, True),  # envelope_hash: NOT NULL, text
        (7,),  # count(*) of validation rows with an empty envelope_hash
    ]

    def __init__(self, conn: _Connection) -> None:
        self.conn = conn

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: object, params: object = None) -> None:
        self.conn.calls.append((statement, params))

    def fetchone(self) -> tuple[bool | int, ...]:
        answer = self._ANSWERS[self.conn.fetched]
        self.conn.fetched += 1
        return answer


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[object, object]] = []
        self.fetched = 0
        self.readonly = False
        self.closed = False

    def set_session(self, *, readonly: bool) -> None:
        self.readonly = readonly

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def close(self) -> None:
        self.closed = True


def _flatten(statement: object) -> str:
    """Render a psycopg2.sql composable (or plain SQL string) without a connection."""
    from psycopg2 import sql

    if isinstance(statement, str):
        return statement
    if isinstance(statement, sql.Composed):
        return "".join(_flatten(part) for part in statement.seq)
    if isinstance(statement, sql.Identifier):
        return ".".join(f'"{name}"' for name in statement.strings)
    assert isinstance(statement, sql.SQL)
    return str(statement.string)


def _reading(**first_key_overrides: Any) -> ModelRecordKeysRead:
    """A healthy two-key reading, with the first key optionally broken."""
    first = ModelRecordKeyReading(
        schema_name="public",
        table_name="event_ledger",
        index_name="uk_event_ledger_kafka_record",
        second_key_column="event_value",
        key_present=True,
        key_valid=True,
        rows_with_empty_second_key=0,
    ).model_copy(update=first_key_overrides)
    return ModelRecordKeysRead(
        database="infra",
        keys=[
            first,
            ModelRecordKeyReading(
                schema_name="public",
                table_name="validation_event_ledger",
                index_name="uk_validation_ledger_kafka_record",
                second_key_column="envelope_hash",
                key_present=True,
                key_valid=True,
                rows_with_empty_second_key=0,
            ),
        ],
    )


def test_the_contract_declares_exactly_the_two_ledger_record_keys() -> None:
    block = yaml.safe_load(_CONTRACT.read_text())["record_key_read"]

    assert block["database"] == {
        "name": "infra",
        "database_url_secret_ref": "env:" + _ENV,
    }
    assert [
        (key["table"], key["index"], key["second_key_column"]) for key in block["keys"]
    ] == _DECLARED_TRIPLES


def test_an_unbound_record_key_database_is_alarmed_and_answers_no_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_ENV, raising=False)

    result = NodeDatabaseSweep().handle(DatabaseSweepRequest(record_keys=True))

    assert result.status == "error"
    assert result.record_key_results is not None
    assert result.record_key_results.database == "infra"
    assert result.record_key_results.alarm == _ALARM
    assert result.record_key_results.keys == []


def test_record_keys_command_over_the_bus_answers_the_declared_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_ENV, raising=False)

    answer = asyncio.run(_over_bus({"record_keys": True}))

    assert answer["status"] == "error"
    reading = answer["record_key_results"]
    assert reading["database"] == "infra"
    assert reading["alarm"] == _ALARM
    assert reading["keys"] == []


def test_the_reader_asks_only_booleans_and_counts_on_a_readonly_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ENV, "postgresql://reader@db.invalid/infra")
    conn = _Connection()

    def connect(_dsn: str) -> _Connection:
        return conn

    reading = read_declared_record_keys(connect=connect)

    assert conn.readonly
    assert conn.closed
    assert [key.table_name for key in reading.keys] == [
        "event_ledger",
        "validation_event_ledger",
    ]
    event, validation = reading.keys
    # event_value is NOT NULL and not text: the database refuses an empty one,
    # so the answer is 0 and the table is never scanned for it.
    assert (
        event.key_present,
        event.key_valid,
        event.rows_with_empty_second_key,
    ) == (True, True, 0)
    assert (validation.key_present, validation.key_valid) == (True, True)
    assert validation.rows_with_empty_second_key == 7

    rendered = [_flatten(statement) for statement, _params in conn.calls]
    assert rendered == [
        sweep_module._INDEX_STATE_SQL,
        sweep_module._COLUMN_STATE_SQL,
        sweep_module._INDEX_STATE_SQL,
        sweep_module._COLUMN_STATE_SQL,
        _COUNT_VALIDATION,
    ]
    assert [
        tuple(params) for _statement, params in conn.calls if params is not None
    ] == [
        ("public.uk_event_ledger_kafka_record", "public.event_ledger"),
        ("public.event_ledger", "event_value"),
        (
            "public.uk_validation_ledger_kafka_record",
            "public.validation_event_ledger",
        ),
        ("public.validation_event_ledger", "envelope_hash"),
    ]
    assert not any(
        word in statement.upper()
        for statement in rendered
        for word in ("DELETE", "TRUNCATE", "DROP ", "UPDATE ", "INSERT ")
    )


@pytest.mark.parametrize(
    ("first_key_overrides", "expected"),
    [
        ({}, "healthy"),
        ({"key_present": False}, "issues_found"),
        ({"key_valid": False}, "issues_found"),
        ({"rows_with_empty_second_key": None}, "issues_found"),
        ({"rows_with_empty_second_key": 3}, "issues_found"),
    ],
)
def test_the_handler_maps_a_reading_to_a_status(
    monkeypatch: pytest.MonkeyPatch,
    first_key_overrides: dict[str, Any],
    expected: str,
) -> None:
    monkeypatch.setattr(
        sweep_module,
        "read_declared_record_keys",
        lambda **_kwargs: _reading(**first_key_overrides),
    )

    result = NodeDatabaseSweep().handle(
        DatabaseSweepRequest(record_keys=True, dry_run=True)
    )

    assert result.status == expected
    assert result.dry_run is True
    assert result.record_key_results == _reading(**first_key_overrides)
