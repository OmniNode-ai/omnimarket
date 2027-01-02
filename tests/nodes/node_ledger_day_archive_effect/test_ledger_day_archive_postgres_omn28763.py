# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: the ledger reader's SQL, on a throwaway cluster holding made-up rows."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest

from omnimarket.models.ledger_day_archive import (
    EnumLedgerArchiveVerdict,
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveSearchRequest,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_rows import (
    HandlerLedgerDayRows,
)
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink
from tests.nodes.ledger_day_archive_containers import (
    archive_container,
    search_container,
)
from tests.nodes.scratch_identity_postgres import server_or_scratch_dsn

pytestmark = pytest.mark.integration

_TOPIC = "onex.evt.test.thing.v1"
_DAY = dt.date(2026, 12, 1)
# The columns of the event ledger's own migration, in a temporary schema.
_DDL = """
CREATE TABLE event_ledger (
    ledger_entry_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic TEXT NOT NULL, partition INTEGER NOT NULL, kafka_offset BIGINT NOT NULL,
    event_key BYTEA, event_value BYTEA NOT NULL,
    onex_headers JSONB NOT NULL DEFAULT '{}', envelope_id UUID, correlation_id UUID,
    event_type TEXT, source TEXT, event_timestamp TIMESTAMPTZ,
    ledger_written_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (topic, partition, kafka_offset)
)
"""


def test_a_day_read_from_the_table_is_listed_found_and_left_in_place(
    tmp_path: Path,
) -> None:
    import pyrage

    dsn = asyncio.run(server_or_scratch_dsn(None))
    schema = f"ledger_{uuid4().hex}"
    envelope = str(uuid4())
    rows = [
        (0, "2026-12-01T00:00:00+00:00", envelope),
        (1, "2026-12-01T23:59:59.999999+00:00", str(uuid4())),
        (2, "2026-12-02T00:00:00+00:00", str(uuid4())),
        (3, "2026-11-30T23:59:59+00:00", str(uuid4())),
    ]
    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(f"CREATE SCHEMA {schema}")
            cur.execute(f"SET search_path TO {schema}")
            cur.execute(_DDL)
            cur.execute(
                "INSERT INTO event_ledger (topic, partition, kafka_offset,"
                " event_value, onex_headers, envelope_id, ledger_written_at)"
                " VALUES (%s, 0, %s, %s, %s, %s, %s)",
                (
                    "onex.evt.other.thing.v1",
                    99,
                    psycopg2.Binary(b'{"n":99}'),
                    json.dumps({}),
                    str(uuid4()),
                    "2026-12-01T12:00:00+00:00",
                ),
            )
            for offset, written, envelope_id in rows:
                cur.execute(
                    "INSERT INTO event_ledger (topic, partition, kafka_offset,"
                    " event_value, onex_headers, envelope_id, ledger_written_at)"
                    " VALUES (%s, 0, %s, %s, %s, %s, %s)",
                    (
                        _TOPIC,
                        offset,
                        psycopg2.Binary(b'{"n":1}\x00'),
                        json.dumps({"b": 1, "a": "x"}),
                        envelope_id,
                        written,
                    ),
                )
        scoped = f"{dsn}{'&' if '?' in dsn else '?'}options=-csearch_path%3D{schema}"
        identity = pyrage.x25519.Identity.generate()
        cipher = AgeArchiveCipher(
            recipient=str(identity.to_public()), identity=str(identity)
        )
        sink = LocalDirArchiveSink(tmp_path / "a")
        result = archive_container(
            source=HandlerLedgerDayRows(),
            sinks=[sink],
            cipher=cipher,
            limit_record=lambda _id: {"keep_days": 14},
            clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
        ).handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY, dsn=scoped))
        assert result.verdict is EnumLedgerArchiveVerdict.LISTED, result.reason
        assert result.file is not None
        assert result.file.rows == 2
        found = search_container(sink=sink, cipher=cipher).handle(
            ModelLedgerArchiveSearchRequest(envelope_id=envelope)
        )
        (row,) = found.rows
        assert (row.topic, row.partition, row.kafka_offset) == (_TOPIC, 0, 0)
        assert row.event_value == b'{"n":1}\x00'
        with admin.cursor() as cur:
            cur.execute("SELECT count(*) FROM event_ledger")
            assert cur.fetchone() == (5,)
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        admin.close()
