# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write and read a ledger day as Parquet, and hash its rows (OMN-28763)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json

import pyarrow as pa
import pyarrow.parquet as pq

from omnimarket.models.ledger_day_archive import (
    ModelLedgerArchiveRow,
    ModelLedgerDayParquet,
    ModelLedgerDayRows,
)

_SCHEMA = pa.schema(
    [
        ("topic", pa.string()),
        ("partition", pa.int64()),
        ("kafka_offset", pa.int64()),
        ("ledger_entry_id", pa.string()),
        ("event_key", pa.binary()),
        ("event_value", pa.binary()),
        ("onex_headers", pa.string()),
        ("envelope_id", pa.string()),
        ("correlation_id", pa.string()),
        ("event_type", pa.string()),
        ("source", pa.string()),
        ("event_timestamp", pa.timestamp("us", tz="UTC")),
        ("ledger_written_at", pa.timestamp("us", tz="UTC")),
    ]
)


class HandlerLedgerDayParquet:
    """One Parquet file of one ledger day, and the sha256 of the rows in it."""

    def handle(self, request: ModelLedgerDayRows) -> ModelLedgerDayParquet:
        return ModelLedgerDayParquet(
            data=self._to_parquet(request.rows),
            content_sha256=self._content_sha256(request.rows),
        )

    @staticmethod
    def _utc(value: dt.datetime | None) -> dt.datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.UTC)
        return value.astimezone(dt.UTC)

    def _to_parquet(self, rows: list[ModelLedgerArchiveRow]) -> bytes:
        arrays: list[pa.Array] = [
            pa.array([r.topic for r in rows], type=pa.string()),
            pa.array([r.partition for r in rows], type=pa.int64()),
            pa.array([r.kafka_offset for r in rows], type=pa.int64()),
            pa.array([r.ledger_entry_id for r in rows], type=pa.string()),
            pa.array([r.event_key for r in rows], type=pa.binary()),
            pa.array([r.event_value for r in rows], type=pa.binary()),
            pa.array([r.onex_headers for r in rows], type=pa.string()),
            pa.array([r.envelope_id for r in rows], type=pa.string()),
            pa.array([r.correlation_id for r in rows], type=pa.string()),
            pa.array([r.event_type for r in rows], type=pa.string()),
            pa.array([r.source for r in rows], type=pa.string()),
            pa.array(
                [self._utc(r.event_timestamp) for r in rows],
                type=pa.timestamp("us", tz="UTC"),
            ),
            pa.array(
                [self._utc(r.ledger_written_at) for r in rows],
                type=pa.timestamp("us", tz="UTC"),
            ),
        ]
        table = pa.Table.from_arrays(arrays, schema=_SCHEMA)
        buf = io.BytesIO()
        pq.write_table(table, buf, compression="zstd")
        return buf.getvalue()

    def parse(self, data: bytes) -> list[ModelLedgerArchiveRow]:
        table = pq.read_table(io.BytesIO(data), schema=_SCHEMA)
        cols = {name: table.column(name).to_pylist() for name in table.column_names}
        rows: list[ModelLedgerArchiveRow] = []
        for i in range(table.num_rows):
            rows.append(
                ModelLedgerArchiveRow(
                    topic=cols["topic"][i],
                    partition=cols["partition"][i],
                    kafka_offset=cols["kafka_offset"][i],
                    ledger_entry_id=cols["ledger_entry_id"][i],
                    event_key=cols["event_key"][i],
                    event_value=cols["event_value"][i],
                    onex_headers=cols["onex_headers"][i],
                    envelope_id=cols["envelope_id"][i],
                    correlation_id=cols["correlation_id"][i],
                    event_type=cols["event_type"][i],
                    source=cols["source"][i],
                    event_timestamp=self._utc(cols["event_timestamp"][i]),
                    ledger_written_at=self._utc(cols["ledger_written_at"][i]),
                )
            )
        return rows

    def _canonical(self, row: ModelLedgerArchiveRow) -> str:
        def b64(v: bytes | None) -> str | None:
            return None if v is None else base64.b64encode(v).decode("ascii")

        def iso(v: dt.datetime | None) -> str | None:
            u = self._utc(v)
            return None if u is None else u.isoformat()

        payload = {
            "topic": row.topic,
            "partition": row.partition,
            "kafka_offset": row.kafka_offset,
            "ledger_entry_id": row.ledger_entry_id,
            "event_key": b64(row.event_key),
            "event_value": b64(row.event_value),
            "onex_headers": row.onex_headers,
            "envelope_id": row.envelope_id,
            "correlation_id": row.correlation_id,
            "event_type": row.event_type,
            "source": row.source,
            "event_timestamp": iso(row.event_timestamp),
            "ledger_written_at": iso(row.ledger_written_at),
        }
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    def _content_sha256(self, rows: list[ModelLedgerArchiveRow]) -> str:
        digest = hashlib.sha256()
        for row in sorted(rows, key=lambda r: (r.partition, r.kafka_offset)):
            digest.update(self._canonical(row).encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()
