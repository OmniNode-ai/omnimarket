# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: a declared table's last write time against real Postgres."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg2
import pytest

from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.classify_table_silence import (
    classify_table_silence,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.freshness_reader import (
    PostgresFreshnessReader,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_declared_tables import (
    load_declared_tables,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    EnumFreshnessState,
    FreshnessPolicyError,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelBrokerDemand,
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


def _connect_or_skip(dsn: str) -> psycopg2.extensions.connection:
    try:
        return psycopg2.connect(dsn)
    except psycopg2.OperationalError as exc:
        raise pytest.skip.Exception(
            f"no reachable Postgres for the table silence proof: {exc}"
        ) from exc


@pytest.fixture
def reader() -> Iterator[PostgresFreshnessReader]:
    dsn = _dsn()
    conn = _connect_or_skip(dsn)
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


@pytest.mark.integration
def test_idle_standalone_writer_with_an_old_row_is_not_alerted(
    reader: PostgresFreshnessReader, tmp_path: Path
) -> None:
    (tmp_path / "node_projection_stamped_log").mkdir()
    (tmp_path / "node_projection_stamped_log" / "contract.yaml").write_text(
        "name: projection_stamped_log\n"
        "event_bus: {subscribe_topics: [evt.a]}\n"
        "db_io:\n"
        "  db_tables:\n"
        f"    - {{name: stamped, schema: {_SCHEMA}, database_ref: application}}\n"
    )
    (table,) = load_declared_tables(
        tmp_path, writer_group_name="omnimarket-projections.{writer}-writer"
    )
    verdict = classify_table_silence(
        table=table,
        now=datetime.now(UTC),
        max_silence_seconds=60,
        last_write_at=_read(reader, table.table_name),
        demand=ModelBrokerDemand(
            records_by_topic={"evt.a": 0},
            live_groups=("dev.omnimarket-projections.stamped-log-writer.consume.v1",),
        ),
    )
    assert verdict.state is EnumFreshnessState.IDLE
    assert verdict.writer_consuming is True


@pytest.mark.integration
def test_an_on_request_writer_reads_its_table_and_owes_no_topic(
    reader: PostgresFreshnessReader, tmp_path: Path
) -> None:
    (tmp_path / "node_redrive").mkdir()
    (tmp_path / "node_redrive" / "contract.yaml").write_text(
        "name: redrive\n"
        "event_bus: {subscribe_topics: []}\n"
        "runtime_dispatch:\n"
        "  on_demand: {command: uv run onex node redrive, owner: a team}\n"
        "db_io:\n"
        "  db_tables:\n"
        f"    - {{name: stamped, schema: {_SCHEMA}, database_ref: application}}\n"
    )
    (table,) = load_declared_tables(
        tmp_path, writer_group_name="omnimarket-projections.{writer}-writer"
    )
    assert [(w.on_request, w.owing_topics) for w in table.writers] == [(True, ())]
    assert _read(reader, table.table_name) is not None
