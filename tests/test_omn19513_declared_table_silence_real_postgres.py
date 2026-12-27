# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: a declared table's last write time against real Postgres."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg2
import pytest

from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.freshness_reader import (
    PostgresFreshnessReader,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    FreshnessPolicyError,
)

_SCHEMA = "omn19513_table_silence_test"


def _dsn() -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        pytest.skip("INTEGRATION_POSTGRES_PASSWORD not set -- no real-DB proof")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"host={host} port={port} user={user} password={password} dbname={db}"


@pytest.fixture
def reader() -> Iterator[PostgresFreshnessReader]:
    dsn = _dsn()
    try:
        conn = psycopg2.connect(dsn)
    except psycopg2.OperationalError as exc:
        pytest.skip(f"no reachable Postgres for the table silence proof: {exc}")
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        cursor.execute(f"CREATE SCHEMA {_SCHEMA}")
        cursor.execute(
            f"CREATE TABLE {_SCHEMA}.stamped (created_at timestamptz DEFAULT now(), "
            "updated_at timestamptz DEFAULT CURRENT_TIMESTAMP, expires_at timestamptz)"
        )
        cursor.execute(f"CREATE TABLE {_SCHEMA}.undated (event_at timestamptz)")
        cursor.execute(
            f"CREATE TABLE {_SCHEMA}.empty (created_at timestamptz DEFAULT now())"
        )
        cursor.execute(
            f"INSERT INTO {_SCHEMA}.stamped VALUES "
            "(now() - interval '2 hours', now() - interval '1 hour', now() + interval '1 day')"
        )
        cursor.execute(f"INSERT INTO {_SCHEMA}.undated VALUES (now())")
    subject = PostgresFreshnessReader(dsn=dsn, now=lambda: datetime.now(UTC))
    try:
        yield subject
    finally:
        subject.close()
        with conn.cursor() as cursor:
            cursor.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        conn.close()


def _read(
    reader: PostgresFreshnessReader, table: str, column: str | None = None
) -> datetime | None:
    return reader.read_last_write(
        schema_name=_SCHEMA,
        table_name=table,
        written_at_column=column,
        timeout_seconds=30,
    )


@pytest.mark.integration
def test_last_write_is_the_newest_database_stamped_column(
    reader: PostgresFreshnessReader,
) -> None:
    found = _read(reader, "stamped")
    assert found is not None
    age = datetime.now(UTC) - found
    assert timedelta(minutes=59) < age < timedelta(minutes=61)


@pytest.mark.integration
def test_named_column_and_empty_table(reader: PostgresFreshnessReader) -> None:
    assert _read(reader, "undated", "event_at") is not None
    assert _read(reader, "empty") is None


@pytest.mark.integration
def test_a_table_with_no_write_time_is_unreadable(
    reader: PostgresFreshnessReader,
) -> None:
    with pytest.raises(FreshnessPolicyError):
        _read(reader, "undated")
