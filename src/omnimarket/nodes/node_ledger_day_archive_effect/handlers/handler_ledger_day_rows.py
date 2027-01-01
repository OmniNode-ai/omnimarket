# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One day and topic of ``event_ledger``, read on a read-only session.

The day is the UTC day of ``ledger_written_at``, which the database sets and
which is never null. This handler holds no statement that writes or removes.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json

from omnimarket.models.ledger_day_archive import (
    ModelLedgerArchiveRow,
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)

_DAY_SQL = """
SELECT topic, partition, kafka_offset, ledger_entry_id::text, event_key,
       event_value, onex_headers, envelope_id::text, correlation_id::text,
       event_type, source, event_timestamp, ledger_written_at
  FROM event_ledger
 WHERE topic = %s AND ledger_written_at >= %s AND ledger_written_at < %s
 ORDER BY partition, kafka_offset
"""


class HandlerLedgerDayRows:
    """Read the ledger rows of one day and topic."""

    def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
        psycopg2 = importlib.import_module("psycopg2")
        start = dt.datetime.combine(request.day, dt.time.min, tzinfo=dt.UTC)
        conn = psycopg2.connect(request.dsn)
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(
                    _DAY_SQL, (request.topic, start, start + dt.timedelta(days=1))
                )
                found = cur.fetchall()
        finally:
            conn.close()
        return ModelLedgerDayRows(
            rows=[
                ModelLedgerArchiveRow(
                    topic=r[0],
                    partition=r[1],
                    kafka_offset=r[2],
                    ledger_entry_id=r[3],
                    event_key=None if r[4] is None else bytes(r[4]),
                    event_value=bytes(r[5]),
                    onex_headers=json.dumps(r[6], sort_keys=True),
                    envelope_id=r[7],
                    correlation_id=r[8],
                    event_type=r[9],
                    source=r[10],
                    event_timestamp=r[11],
                    ledger_written_at=r[12],
                )
                for r in found
            ]
        )
