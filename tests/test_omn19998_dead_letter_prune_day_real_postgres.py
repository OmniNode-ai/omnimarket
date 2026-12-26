# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real-Postgres proof that a prune deletes only the archived day (OMN-28450).

A broker that lost its log issues offsets from zero again, so two days of one
dead-letter topic can hold a row at the same position. Only the older day was
archived, so only its row may go.
"""

from __future__ import annotations

import datetime as dt
from uuid import uuid4

import psycopg2
import pytest

from omnimarket.nodes.node_dead_letter_prune_effect.handlers.postgres_dead_letter_store import (
    PostgresDeadLetterStore,
)

pytestmark = pytest.mark.integration

_TOPIC = "onex.dlq.omnibase-infra.events.v1"
_ARCHIVED = dt.datetime(2026, 8, 21, 10, tzinfo=dt.UTC)
_NEWER = dt.datetime(2026, 9, 24, 10, tzinfo=dt.UTC)


def test_the_newer_row_at_an_archived_position_stays(
    integration_postgres_dsn: str,
) -> None:
    schema = f"omn19998_{uuid4().hex[:12]}"
    joiner = "&" if "?" in integration_postgres_dsn else "?"
    admin = psycopg2.connect(integration_postgres_dsn)
    admin.autocommit = True
    store = PostgresDeadLetterStore(
        f"{integration_postgres_dsn}{joiner}options=-csearch_path%3D{schema}"
    )
    try:
        with admin.cursor() as cur:
            cur.execute(f"CREATE SCHEMA {schema}")
            cur.execute(
                f"CREATE TABLE {schema}.event_ledger (topic text, partition int, "
                "kafka_offset bigint, event_timestamp timestamptz, "
                "ledger_written_at timestamptz)"
            )
            cur.executemany(
                f"INSERT INTO {schema}.event_ledger VALUES (%s, 0, 10, %s, now())",
                [(_TOPIC, _ARCHIVED), (_TOPIC, _NEWER)],
            )

            deleted = store.delete_offsets(
                topic=_TOPIC, partition=0, day=_ARCHIVED.date(), offsets=[10]
            )

            cur.execute(f"SELECT event_timestamp FROM {schema}.event_ledger")
            assert (deleted, cur.fetchall()) == (1, [(_NEWER,)])
    finally:
        store.close()
        with admin.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        admin.close()
