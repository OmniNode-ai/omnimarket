# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two sources of the exact daily receipt: ``work_ledger_rows`` and the accepted-row topic (OMN-23153).

Each side is read for one UTC day and in full, or the read raises. The DSN is the caller's; the broker is the
one the projection node's overlay declares.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Any, Protocol

import yaml

from omnimarket.handlers.bus_binding.node_broker import resolve_dialable_broker
from omnimarket.handlers.work_ledger_daily_receipt import load_daily_receipt_config
from omnimarket.handlers.work_ledger_fold import parse_stamp
from omnimarket.models.model_work_ledger_accepted_row import ModelAcceptedRowEvent
from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_daily_receipt import (
    ModelDailyReceiptRow,
)
from omnimarket.topic_namespace import apply_topic_namespace

NODE = "node_projection_work_ledger"
_SELECT_DAY_ROWS = """
    SELECT row_id, row_ts, projected_at,
           CASE WHEN ledger_seq_provisional THEN NULL ELSE ledger_seq END AS ledger_seq
    FROM omninode_internal.work_ledger_rows
    WHERE ledger_id = $1 AND row_ts >= $2 AND row_ts < $3
"""


class ProtocolDayRows(Protocol):
    """The two sources of the receipt. Each raises when it cannot read its side in full."""

    async def table_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]: ...

    async def topic_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]: ...


def accepted_row(
    value: bytes, seen_at: datetime, ledger_id: str
) -> ModelDailyReceiptRow | None:
    """One accepted-row message as a receipt row; None for another ledger. A bad message raises."""
    document = json.loads(value)
    if isinstance(document, dict) and isinstance(document.get("payload"), dict):
        document = document["payload"]
    event = ModelAcceptedRowEvent.model_validate(document)
    if event.ledger_id != ledger_id:
        return None
    return ModelDailyReceiptRow(
        row_id=event.row_id,
        ledger_seq=event.ledger_seq,
        row_ts=parse_stamp(event.raw_row.split(" | ", 1)[0]),
        seen_at=seen_at,
    )


def _projection_contract() -> dict[str, Any]:
    text = (
        resources.files("omnimarket.nodes.node_projection_work_ledger")
        .joinpath("contract.yaml")
        .read_text()
    )
    contract: dict[str, Any] = yaml.safe_load(text)
    return contract


class LiveDayRows:
    """``work_ledger_rows`` through the DSN, and the accepted-row topic through the declared broker."""

    def __init__(self, dsn: str) -> None:
        contract = _projection_contract()
        self._dsn = dsn
        self._ledger_id: str = contract["work_ledger"]["ledger_id"]
        self._topic: str = contract["published_events"][0]["topic"]

    async def table_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]:
        # lazy: only the live read needs a database driver
        from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter

        database = AsyncpgAdapter(self._dsn, min_size=1, max_size=1)
        await database.connect()
        try:
            records = await database.execute(
                _SELECT_DAY_ROWS, self._ledger_id, start, end
            )
        finally:
            await database.close()
        return [
            ModelDailyReceiptRow(
                row_id=record["row_id"],
                ledger_seq=record["ledger_seq"],
                row_ts=record["row_ts"],
                seen_at=record["projected_at"],
            )
            for record in records
        ]

    async def topic_rows(
        self, start: datetime, end: datetime
    ) -> Sequence[ModelDailyReceiptRow]:
        deadline = load_daily_receipt_config().read_deadline_seconds
        return await asyncio.wait_for(self._read_topic(start, end), deadline)

    async def _read_topic(
        self, start: datetime, end: datetime
    ) -> list[ModelDailyReceiptRow]:
        from aiokafka import AIOKafkaConsumer

        config = load_daily_receipt_config()
        broker = resolve_dialable_broker(NODE)
        options: dict[str, str] = {}
        if broker.sasl_mechanism is not None:
            options["sasl_mechanism"] = broker.sasl_mechanism
        if broker.sasl_username is not None:
            options["sasl_plain_username"] = broker.sasl_username
        if broker.sasl_password is not None:
            options["sasl_plain_password"] = broker.sasl_password.get_secret_value()
        name = apply_topic_namespace(self._topic)
        # no group: every partition is assigned at start and nothing is committed
        consumer: Any = AIOKafkaConsumer(
            name,
            bootstrap_servers=broker.bootstrap_servers,
            security_protocol=broker.security_protocol or "PLAINTEXT",
            group_id=None,
            enable_auto_commit=False,
            **options,
        )
        await consumer.start()
        found: list[ModelDailyReceiptRow] = []
        try:
            tps = sorted(consumer.assignment(), key=lambda tp: tp.partition)
            if not tps:
                raise LookupError(f"topic {name} has no partitions")
            ends = await consumer.end_offsets(tps)
            # the slack keeps a publisher's clock skew from losing a row
            since = start - timedelta(minutes=config.clock_slack_minutes)
            since_ms = int(since.timestamp() * 1000)
            starts = await consumer.offsets_for_times(dict.fromkeys(tps, since_ms))
            pending = set()
            for tp in tps:
                at = starts.get(tp)
                if at is None or at.offset >= ends[tp]:
                    continue
                consumer.seek(tp, at.offset)
                pending.add(tp)
            while pending:
                batch = await consumer.getmany(
                    *pending, timeout_ms=config.poll_timeout_ms
                )
                if not batch:
                    # a partial read would report every unread row as extra
                    raise TimeoutError(f"topic {name} stopped before its end offset")
                for tp, records in batch.items():
                    for record in records:
                        if record.offset >= ends[tp] or record.value is None:
                            continue
                        row = accepted_row(
                            record.value,
                            datetime.fromtimestamp(record.timestamp / 1000, tz=UTC),
                            self._ledger_id,
                        )
                        if row is not None and start <= row.row_ts < end:
                            found.append(row)
                    if await consumer.position(tp) >= ends[tp]:
                        pending.discard(tp)
        finally:
            await consumer.stop()
        return found
