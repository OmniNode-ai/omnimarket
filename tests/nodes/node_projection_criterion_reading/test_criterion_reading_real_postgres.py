# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real Postgres proof of the lab reading write path: parameter types, the conflict key and the read back."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest
import yaml

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_criterion_reading.handlers import (
    handler_criterion_reading_writer,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.read_page import read_projection_page
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.table_reader import TableRowSource
from tests.test_omn21970_daily_and_cursor_real_postgres import _Postgres
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres

pytestmark = pytest.mark.integration

_SCHEMA = "omn28328_criterion_reading_write_path_test"
_MIGRATIONS = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_criterion_reading/migrations"
)
_EVENT: dict[str, Any] = {
    "correlation_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
    "reading": {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": "a" * 64,
        "verdict": "not_met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T12:00:00+00:00",
        "reader_lane": "q-second-worker",
        "reader_run": "run-1",
        "reader_started_at": "2026-12-26T10:00:00+00:00",
    },
}


def _dsn_or_skip() -> str:
    secret = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not secret:
        pytest.skip("no Postgres credential is set for the write-path proof")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return (
        "postgresql://"
        + quote_plus(user)
        + ":"
        + quote_plus(secret)
        + f"@{host}:{port}/{db}"
    )


@pytest.fixture
async def dsn() -> AsyncIterator[str]:
    url = _dsn_or_skip()
    conn = await asyncpg.connect(url)
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for name in (
            "0000_create_criterion_readings.sql",
            "0001_add_control_and_contradiction.sql",
        ):
            body = (_MIGRATIONS / name).read_text()
            # The grants name the runtime role, which a throwaway database does not have.
            body = body.split("-- The writer inserts and reads back")[0]
            await conn.execute(body.replace("omninode_internal", _SCHEMA))
        yield url
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_redelivery_keeps_one_row_and_publishes_it_again(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = handler_criterion_reading_writer
    for name in ("_INSERT", "_SELECT"):
        monkeypatch.setattr(
            module, name, getattr(module, name).replace("omninode_internal", _SCHEMA)
        )
    sent: list[dict[str, Any]] = []

    adapter = AsyncpgAdapter(dsn=dsn)

    class _Writer(module.CriterionReadingProjectionWriter):
        @property
        def db(self) -> Any:
            return adapter

        async def publish_snapshot_delta(self, exposure: Any, **kw: Any) -> bool:
            sent.append(kw["row"])
            return True

    writer = _Writer()
    meta = MessageMeta(partition=0, offset=0, fallback_id="0", topic="t")
    for _ in range(2):
        await writer.project_event("t", dict(_EVENT), meta)
        await adapter.connect()
        rows = await adapter.execute(
            f"SELECT COUNT(*) AS n FROM {_SCHEMA}.criterion_readings"
        )
        assert rows[0]["n"] == 1
        await adapter.close()
    assert len(sent) == 2
    assert sent[0] == sent[1]


@pytest.mark.integration
async def test_contradiction_stays_visible_on_typed_values(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = handler_criterion_reading_writer
    for name in ("_INSERT", "_SELECT"):
        monkeypatch.setattr(
            module, name, getattr(module, name).replace("omninode_internal", _SCHEMA)
        )
    sent: list[dict[str, Any]] = []
    adapter = AsyncpgAdapter(dsn=dsn)

    class _Writer(module.CriterionReadingProjectionWriter):
        @property
        def db(self) -> Any:
            return adapter

        async def publish_snapshot_delta(self, exposure: Any, **kw: Any) -> bool:
            sent.append(kw["row"])
            return True

    writer = _Writer()
    meta = MessageMeta(partition=0, offset=0, fallback_id="0", topic="t")

    async def deliver(**over: Any) -> dict[str, Any]:
        event = {**_EVENT, "reading": {**_EVENT["reading"], **over}}
        result = await writer._project(event, meta)
        return {**result, **sent[-1]}

    first = await deliver()
    assert first["rows_upserted"] == 1
    # The same instant written another way, and the same object keys in another order, are the same values.
    again = await deliver(
        read_at="2026-12-26T13:00:00+01:00",
        expected={"value": "ok", "comparison": "contains"},
    )
    assert again["rows_upserted"] == 0
    assert again["contradicted_by"] is None
    other = await deliver(verdict="could_not_read")
    assert other["rows_upserted"] == 1
    assert other["verdict"] == "not_met"
    assert other["projected_at"] == first["projected_at"]
    assert "could_not_read" in other["contradicted_by"]
    old_again = await deliver()
    assert old_again["contradicted_by"] == other["contradicted_by"]
    third = await deliver(verdict="not_met", reader_run="run-9")
    assert third["rows_upserted"] == 0
    assert third["contradicted_by"] == other["contradicted_by"]
    assert old_again["control_command"] is None
    assert old_again["control_kept"] is False


_OLD_FILE = "0000_create_criterion_readings.sql"
_NEW_FILE = "0001_add_control_and_contradiction.sql"


async def _apply(conn: asyncpg.Connection, schema: str, name: str) -> None:
    body = (_MIGRATIONS / name).read_text()
    body = body.split("-- The writer inserts and reads back")[0]
    await conn.execute(body.replace("omninode_internal", schema))


async def _insert_reading(
    conn: asyncpg.Connection, schema: str, label: str, **control: str
) -> None:
    columns = {
        "ticket_id": "OMN-1",
        "criterion_label": label,
        "correlation_id": str(uuid4()),
        "criterion_hash": "a" * 64,
        "verdict": "not_met",
        "revisions": '[{"repository": "omnimarket", "commit": "c"}]',
        "running_path": "",
        "running_line": "",
        "command": "onex run-node node_x",
        "expected": '{"comparison": "contains", "value": "ok"}',
        "read_at": datetime(2026, 12, 26, 12, tzinfo=UTC),
        "reader_lane": "q-second-worker",
        "reader_run": "run-1",
        "reader_started_at": datetime(2026, 12, 26, 10, tzinfo=UTC),
        "projected_at": datetime(2026, 12, 26, 12, tzinfo=UTC),
        "bound_check": "",
        **control,
    }
    marks = ", ".join(f"${n}" for n in range(1, len(columns) + 1))
    await conn.execute(
        f"INSERT INTO {schema}.criterion_readings ({', '.join(columns)}) VALUES ({marks})",
        *columns.values(),
    )


async def _query_api_read(pg: _Postgres, schema: str) -> tuple[int, Any]:
    """The read the query API makes: the exposure built from the node's contract."""
    contract_path = _MIGRATIONS.parent / "contract.yaml"
    (cfg,) = load_projection_exposures_from_contract(
        yaml.safe_load(contract_path.read_text()),
        _MIGRATIONS.parent.name,
        contract_path,
    )
    scoped = cfg.model_copy(update={"relation_schema": schema, "bus_backed": True})
    source = TableRowSource.for_database_url(pg.dsn(schema))
    try:
        page = await read_projection_page(
            cfg.topic, topic_map={cfg.topic: scoped}, source=source, tenant=None
        )
    finally:
        await source.close()
    return page.status_code, page.body


@pytest.mark.parametrize("files", [(_OLD_FILE,), (_OLD_FILE, _NEW_FILE)])
async def test_contradiction_stays_visible_to_the_query_api_read(
    postgres: _Postgres, files: tuple[str, ...]
) -> None:
    schema = f"omn28328_read_{uuid4().hex[:12]}"
    conn = await asyncpg.connect(**postgres.connect_kwargs())
    try:
        await conn.execute(f"CREATE SCHEMA {schema}")
        await _apply(conn, schema, _OLD_FILE)
        await _insert_reading(conn, schema, "AC1")
        if _NEW_FILE not in files:
            status, body = await _query_api_read(postgres, schema)
            # The read names what is missing; the second file is installed first.
            assert (status, body["error"]) == (503, "projection_column_missing"), body
            return
        await _apply(conn, schema, _NEW_FILE)
        await _insert_reading(
            conn,
            schema,
            "AC2",
            control_command="onex run-node node_x --input broken",
            control_line="node_x answered refused",
        )
        status, body = await _query_api_read(postgres, schema)
        assert status == 200, body
        served = {row["criterion_label"]: row for row in body["rows"]}
        assert served["AC1"]["control_command"] is None
        assert served["AC1"]["control_line"] is None
        assert served["AC2"]["control_line"] == "node_x answered refused"
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await conn.close()
