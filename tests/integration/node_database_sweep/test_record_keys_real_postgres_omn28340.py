# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared record keys read against a real, disposable PostgreSQL (OMN-28340).

Only a real database can prove the branches the reader picks between: a text
second key counted for NULL and '', a NOT NULL non-text column that cannot hold
an empty one (answered 0 without a scan), an INVALID unique index left behind
by a failed CREATE UNIQUE INDEX CONCURRENTLY, and a dropped index. The answer
carries booleans and counts only — the secrecy case asserts that none of the
inserted topic, hash or payload strings can appear in it.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg2
import pytest
import yaml

from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    ModelRecordKeysRead,
    read_declared_record_keys,
)
from tests.test_omn15359_ac3_replay_real_postgres import (
    local_postgres as local_postgres,  # registered as a pytest fixture
)

pytestmark = pytest.mark.integration

_EVENT_TABLE = """
    CREATE TABLE "{schema}".event_ledger (
        "topic" text,
        "partition" int,
        "kafka_offset" bigint,
        "event_value" bytea NOT NULL
    )
"""
_VALIDATION_TABLE = """
    CREATE TABLE "{schema}".validation_event_ledger (
        "kafka_topic" text,
        "kafka_partition" int,
        "kafka_offset" bigint,
        "envelope_hash" text NOT NULL
    )
"""
_EVENT_INDEX = (
    'CREATE UNIQUE INDEX uk_event_ledger_kafka_record ON "{schema}".event_ledger '
    '("topic", "partition", "kafka_offset", sha256("event_value"))'
)
_VALIDATION_INDEX = (
    "CREATE UNIQUE INDEX {concurrently}uk_validation_ledger_kafka_record "
    'ON "{schema}".validation_event_ledger '
    '("kafka_topic", "kafka_partition", "kafka_offset", "envelope_hash")'
)

_TOPIC = "omn28340-topic-secret"
_PAYLOAD = b"omn28340-payload-secret"
_VTOPIC = "omn28340-vtopic-secret"
_HASH = "omn28340-hash-secret"
_SECRETS = (_TOPIC, _VTOPIC, _HASH, "omn28340-payload-secret")


@pytest.fixture
def dsn(request: pytest.FixtureRequest) -> str:
    """CI's INTEGRATION_POSTGRES_* database when set, else a disposable local one."""
    password = os.environ.get("INTEGRATION_POSTGRES_PASSWORD")
    if password:
        host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
        port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
        database = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
        user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
        return f"postgresql://{user}:{password}@{host}:{port}/{database}"
    pg = request.getfixturevalue("local_postgres")[0]
    return f"postgresql://postgres@/{pg.database}?host={pg.host}"


@contextmanager
def _scratch(dsn: str) -> Iterator[tuple[str, Any]]:
    """A uniquely named schema holding the two ledger tables, dropped at the end."""
    schema = f"omn28340_{uuid.uuid4().hex[:12]}"
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(_EVENT_TABLE.format(schema=schema))
            cur.execute(_VALIDATION_TABLE.format(schema=schema))
        conn.commit()
        try:
            yield schema, conn
        finally:
            with conn.cursor() as cur:
                cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            conn.commit()
    finally:
        conn.close()


def _create_indexes(conn: Any, schema: str, *, validation: bool = True) -> None:
    with conn.cursor() as cur:
        cur.execute(_EVENT_INDEX.format(schema=schema))
        if validation:
            cur.execute(_VALIDATION_INDEX.format(schema=schema, concurrently=""))
    conn.commit()


def _read(tmp_path: Path, schema: str, dsn: str) -> ModelRecordKeysRead:
    """A temporary contract declaring only ``record_key_read`` on the scratch schema."""
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "record_key_read": {
                    "database": {
                        "name": "infra",
                        "database_url_secret_ref": "env:OMNIBASE_INFRA_DB_URL",
                    },
                    "keys": [
                        {
                            "schema": schema,
                            "table": "event_ledger",
                            "index": "uk_event_ledger_kafka_record",
                            "second_key_column": "event_value",
                        },
                        {
                            "schema": schema,
                            "table": "validation_event_ledger",
                            "index": "uk_validation_ledger_kafka_record",
                            "second_key_column": "envelope_hash",
                        },
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as env:
        env.setenv("OMNIBASE_INFRA_DB_URL", dsn)
        return read_declared_record_keys(contract)


def _by_table(read: ModelRecordKeysRead) -> dict[str, Any]:
    return {key.table_name: key for key in read.keys}


def test_both_keys_present_valid_and_no_empty_rows_and_no_row_value_leaves(
    dsn: str, tmp_path: Path
) -> None:
    with _scratch(dsn) as (schema, conn):
        _create_indexes(conn, schema)
        with conn.cursor() as cur:
            cur.execute(
                f'INSERT INTO "{schema}".event_ledger '
                '("topic", "partition", "kafka_offset", "event_value") '
                "VALUES (%s, %s, %s, %s)",
                (_TOPIC, 0, 1, _PAYLOAD),
            )
            cur.execute(
                f'INSERT INTO "{schema}".validation_event_ledger '
                '("kafka_topic", "kafka_partition", "kafka_offset", "envelope_hash") '
                "VALUES (%s, %s, %s, %s)",
                (_VTOPIC, 0, 1, _HASH),
            )
        conn.commit()

        read = _read(tmp_path, schema, dsn)

        assert read.alarm == ""
        assert read.error == ""
        assert set(_by_table(read)) == {"event_ledger", "validation_event_ledger"}
        for key in read.keys:
            assert (key.key_present, key.key_valid) == (True, True)
            assert key.rows_with_empty_second_key == 0
        dumped = read.model_dump_json()
        for secret in _SECRETS:
            assert secret not in dumped, secret


def test_an_empty_string_second_key_is_counted(dsn: str, tmp_path: Path) -> None:
    with _scratch(dsn) as (schema, conn):
        _create_indexes(conn, schema)
        with conn.cursor() as cur:
            for offset, hash_value in ((1, _HASH), (2, "")):
                cur.execute(
                    f'INSERT INTO "{schema}".validation_event_ledger '
                    '("kafka_topic", "kafka_partition", "kafka_offset", "envelope_hash") '
                    "VALUES (%s, %s, %s, %s)",
                    (_VTOPIC, 0, offset, hash_value),
                )
        conn.commit()

        read = _read(tmp_path, schema, dsn)

        keys = _by_table(read)
        assert keys["validation_event_ledger"].rows_with_empty_second_key == 1
        assert keys["event_ledger"].rows_with_empty_second_key == 0


def test_an_invalid_unique_index_answers_present_but_not_valid(
    dsn: str, tmp_path: Path
) -> None:
    with _scratch(dsn) as (schema, conn):
        _create_indexes(conn, schema, validation=False)
        with conn.cursor() as cur:
            for _ in range(2):  # duplicate rows: a unique index cannot be built
                cur.execute(
                    f'INSERT INTO "{schema}".validation_event_ledger '
                    '("kafka_topic", "kafka_partition", "kafka_offset", "envelope_hash") '
                    "VALUES (%s, %s, %s, %s)",
                    (_VTOPIC, 0, 1, _HASH),
                )
        conn.commit()
        conn.autocommit = True  # CREATE INDEX CONCURRENTLY cannot run in a transaction
        with conn.cursor() as cur, pytest.raises(psycopg2.Error):
            cur.execute(
                _VALIDATION_INDEX.format(schema=schema, concurrently="CONCURRENTLY ")
            )
        conn.autocommit = False

        read = _read(tmp_path, schema, dsn)

        keys = _by_table(read)
        validation = keys["validation_event_ledger"]
        assert (validation.key_present, validation.key_valid) == (True, False)
        assert keys["event_ledger"].key_valid is True


def test_a_dropped_index_answers_not_present(dsn: str, tmp_path: Path) -> None:
    with _scratch(dsn) as (schema, conn):
        _create_indexes(conn, schema)
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{schema}".uk_validation_ledger_kafka_record')
        conn.commit()

        read = _read(tmp_path, schema, dsn)

        keys = _by_table(read)
        validation = keys["validation_event_ledger"]
        assert (validation.key_present, validation.key_valid) == (False, False)
        assert keys["event_ledger"].key_present is True


def test_a_nullable_second_key_column_counts_its_null_rows(
    dsn: str, tmp_path: Path
) -> None:
    with _scratch(dsn) as (schema, conn):
        _create_indexes(conn, schema)
        with conn.cursor() as cur:
            cur.execute(
                f'ALTER TABLE "{schema}".event_ledger '
                'ALTER COLUMN "event_value" DROP NOT NULL'
            )
            cur.execute(
                f'INSERT INTO "{schema}".event_ledger '
                '("topic", "partition", "kafka_offset") VALUES (%s, %s, %s)',
                (_TOPIC, 0, 1),
            )
            cur.execute(
                f'INSERT INTO "{schema}".event_ledger '
                '("topic", "partition", "kafka_offset", "event_value") '
                "VALUES (%s, %s, %s, %s)",
                (_TOPIC, 0, 2, _PAYLOAD),
            )
        conn.commit()

        read = _read(tmp_path, schema, dsn)

        keys = _by_table(read)
        event = keys["event_ledger"]
        assert (event.key_present, event.key_valid) == (True, True)
        assert event.rows_with_empty_second_key == 1
        assert keys["validation_event_ledger"].rows_with_empty_second_key == 0
