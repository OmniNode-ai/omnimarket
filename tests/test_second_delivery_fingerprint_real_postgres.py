# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28338: a runtime-error record read again from its topic place adds nothing.

Runs the writer through ``handle``, the entry the runtime dispatches, against a
real server with this node's own migrations in a throwaway database.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest
import yaml

from omnimarket.nodes.node_projection_runtime_error_fingerprints.handlers.handler_runtime_error_fingerprint_runner import (
    RuntimeErrorFingerprintProjectionWriter,
)
from tests.test_omn19514_ticket_id_projection_real_postgres import _Postgres
from tests.test_omn19514_ticket_id_projection_real_postgres import postgres as postgres

pytestmark = pytest.mark.integration

_NODE = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_runtime_error_fingerprints"
)
_MIGRATIONS = (
    "0000_create_runtime_error_fingerprints.sql",
    "0002_add_last_applied_event_id.sql",
    "0003_add_applied_places.sql",
)
_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


async def _admin(pg: _Postgres, database: str, sql: str) -> list[Any]:
    conn = await asyncpg.connect(**{**pg.connect_kwargs(), "database": database})
    try:
        if sql.lstrip().upper().startswith("SELECT"):
            return list(await conn.fetch(sql))
        await conn.execute(sql)
        return []
    finally:
        await conn.close()


@pytest.fixture
def database(postgres: _Postgres) -> Iterator[str]:
    name = f"omn28338_{uuid4().hex[:10]}"
    asyncio.run(_admin(postgres, postgres.database, f"CREATE DATABASE {name}"))
    try:
        ddl = "CREATE SCHEMA omninode_internal;\n" + "\n".join(
            (_NODE / "migrations" / m).read_text() for m in _MIGRATIONS
        )
        asyncio.run(_admin(postgres, name, ddl))
        yield name
    finally:
        asyncio.run(
            _admin(
                postgres,
                postgres.database,
                f"DROP DATABASE IF EXISTS {name} WITH (FORCE)",
            )
        )


@pytest.fixture
def writer(
    postgres: _Postgres, database: str, monkeypatch: pytest.MonkeyPatch
) -> RuntimeErrorFingerprintProjectionWriter:
    projection_writer = RuntimeErrorFingerprintProjectionWriter()
    auth = quote_plus(postgres.user)
    if postgres.password:
        auth += ":" + quote_plus(postgres.password)
    projection_writer.bind_projection_database_url(
        f"postgresql://{auth}@{postgres.host}:{postgres.port}/{database}"
    )
    monkeypatch.setattr(
        projection_writer, "publish_snapshot_delta", AsyncMock(return_value=True)
    )
    return projection_writer


def _record(minute: int, *, event_id: str | None = None) -> dict[str, Any]:
    """One record of one fingerprint, in the shape the log bridge publishes."""
    return {
        "event_id": str(uuid4()) if event_id is None else event_id,
        "logger_family": "test.logger.omn28338",
        "log_level": "ERROR",
        "message_template": "Database connection failed to host db-primary",
        "occurrence_count_local": 1,
        "emitted_at": (_T0 + timedelta(minutes=minute)).isoformat(),
    }


def _deliver(
    writer: RuntimeErrorFingerprintProjectionWriter,
    record: dict[str, Any],
    offset: int,
    *,
    partition: int = 0,
) -> int:
    result = writer.handle({**record, "_partition": partition, "_offset": offset})
    return int(result["fingerprint_rows"][0]["occurrence_count"])


def test_second_delivery_fingerprint_after_another_record_adds_nothing(
    writer: RuntimeErrorFingerprintProjectionWriter,
) -> None:
    first, second = _record(0), _record(1)
    assert _deliver(writer, first, 10) == 1
    assert _deliver(writer, second, 11) == 2
    # The consumer group set back over both records, then read twice more.
    for _ in range(2):
        assert _deliver(writer, first, 10) == 2
        assert _deliver(writer, second, 11) == 2
    assert _deliver(writer, _record(2), 12) == 3


def test_second_delivery_fingerprint_counts_every_different_record(
    writer: RuntimeErrorFingerprintProjectionWriter,
) -> None:
    assert _deliver(writer, _record(5), 100) == 1
    # Another partition has its own offsets.
    other = _record(1)
    assert _deliver(writer, other, 100, partition=1) == 2
    assert _deliver(writer, other, 100, partition=1) == 2
    # Records without an id are still different records.
    assert _deliver(writer, _record(6, event_id=""), 101) == 3
    assert _deliver(writer, _record(7, event_id=""), 102) == 4


def test_second_delivery_fingerprint_counts_after_topic_places_start_again(
    writer: RuntimeErrorFingerprintProjectionWriter,
) -> None:
    assert _deliver(writer, _record(0), 0) == 1
    assert _deliver(writer, _record(1), 1) == 2
    # The topic was recreated: offsets start again, the records are newer.
    reborn, later = _record(60), _record(61)
    assert _deliver(writer, reborn, 0) == 3
    assert _deliver(writer, later, 1) == 4
    assert _deliver(writer, reborn, 0) == 4
    assert _deliver(writer, later, 1) == 4


def test_second_delivery_fingerprint_counts_records_applied_out_of_order(
    writer: RuntimeErrorFingerprintProjectionWriter,
) -> None:
    newest, older = _record(9), _record(8)
    assert _deliver(writer, newest, 21) == 1
    assert _deliver(writer, older, 20) == 2
    assert _deliver(writer, newest, 21) == 2
    assert _deliver(writer, older, 20) == 2


def test_second_delivery_fingerprint_holds_past_the_applied_window(
    writer: RuntimeErrorFingerprintProjectionWriter,
) -> None:
    writer.applied_place_window = 3
    records = [_record(minute) for minute in range(8)]
    for offset, record in enumerate(records):
        assert _deliver(writer, record, offset) == offset + 1
    for offset, record in enumerate(records):
        assert _deliver(writer, record, offset) == 8
    # Offsets start again below the floor: newer records still count.
    assert _deliver(writer, _record(30), 0) == 9


def test_second_delivery_fingerprint_is_declared_idempotent() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    assert contract["descriptor"]["idempotent"] is True
