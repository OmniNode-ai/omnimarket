# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21161: the contract step makes the route part of usage_by_model_day's key, on real Postgres.

Failure modes, each caught below:
F1 the three-column primary key is still the key after the migration (AC1).
F2 a separate four-column unique index is left beside the new key (AC1).
F3 a second run of the migration fails or changes anything (AC1, re-runnable).
F4 rows stored before the migration change in count or values (AC3).
F5 after the migration the writer still folds a model's day under not_tier_routed (AC2).
F6 a write under either route raises once the four columns are the key (AC2).
F7 with a writer holding the table, the migration waits without limit instead of failing fast and changing nothing.

Runs only against the database named by INTEGRATION_POSTGRES_* (the module skips otherwise; a skip is not proof).
"""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
    HandlerProjectionUsageByModelDay,
)
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_usage_by_model_day_writer import (
    write_usage_call,
)
from omnimarket.nodes.node_projection_usage_by_model_day.models import (
    ModelUsageCallEvent,
)
from tests.test_omn19978_usage_by_model_day_real_postgres import _connect_or_skip

pytestmark = pytest.mark.integration

_DIR = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_usage_by_model_day/migrations"
)
_BEFORE = (
    "0000_create_usage_by_model_day.sql",
    "0002_usage_by_model_day_measured_cost.sql",
    "0003_usage_by_model_day_tier_share.sql",
    "0004_usage_by_model_day_backends.sql",
)
_CONTRACT = _DIR / "0005_usage_by_model_day_tier_key.sql"
_TENANT = "omn21161-tenant"
_MODEL = "vendor/model-a"


def _sql(path: Path, schema: str) -> str:
    return path.read_text(encoding="utf-8").replace("public.", f"{schema}.")


def _call(
    call_id: str, day: str, tier: str, prompt: int, cost: str
) -> ModelUsageCallEvent:
    return ModelUsageCallEvent.model_validate(
        {
            "call_id": call_id,
            "model_name": _MODEL,
            "timestamp": f"{day}T10:00:00Z",
            "prompt_tokens": prompt,
            "completion_tokens": prompt // 10,
            "estimated_cost_usd": float(cost),
            "tenant_id": _TENANT,
            "cost_tier_name": tier,
        }
    )


async def _write(
    conn: asyncpg.Connection, schema: str, event: ModelUsageCallEvent
) -> None:
    async with conn.transaction():
        await write_usage_call(
            conn, HandlerProjectionUsageByModelDay().handle(event), schema=schema
        )


async def _key(conn: asyncpg.Connection, schema: str) -> list[str]:
    rows = await conn.fetch(
        """
        SELECT a.attname
        FROM pg_constraint AS c
        JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = $1::regclass AND c.contype = 'p'
        ORDER BY array_position(c.conkey, a.attnum)
        """,
        f"{schema}.usage_by_model_day",
    )
    return [r["attname"] for r in rows]


async def _route_key_indexes(conn: asyncpg.Connection, schema: str) -> list[str]:
    rows = await conn.fetch(
        """
        SELECT i.relname
        FROM pg_index AS x JOIN pg_class AS i ON i.oid = x.indexrelid
        WHERE x.indrelid = $1::regclass AND x.indisunique
          AND (
              SELECT array_agg(a.attname::text ORDER BY k.ord)
              FROM unnest(x.indkey) WITH ORDINALITY AS k(attnum, ord)
              JOIN pg_attribute AS a ON a.attrelid = x.indrelid AND a.attnum = k.attnum
          ) = ARRAY['tenant_id', 'usage_day', 'model_id', 'cost_tier_name']
        ORDER BY i.relname
        """,
        f"{schema}.usage_by_model_day",
    )
    return [r["relname"] for r in rows]


async def _rows(conn: asyncpg.Connection, schema: str) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        f"SELECT * FROM {schema}.usage_by_model_day ORDER BY usage_day, model_id, cost_tier_name"
    )
    return [{k: v for k, v in dict(r).items() if k != "updated_at"} for r in rows]


async def _provision(conn: asyncpg.Connection) -> str:
    schema = f"omn21161_{uuid4().hex[:12]}"
    await conn.execute(f"CREATE SCHEMA {schema}")
    for name in _BEFORE:
        await conn.execute(_sql(_DIR / name, schema))
    return schema


async def test_the_route_becomes_the_key_and_the_writer_splits_each_day() -> None:
    conn = await _connect_or_skip()
    schema = await _provision(conn)
    try:
        # Under the three-column key: one model, one day, two routes fold into one row.
        await _write(
            conn, schema, _call("a1", "2026-12-18", "tenant_overlay", 100, "0.001")
        )
        await _write(conn, schema, _call("a2", "2026-12-18", "local", 200, "0.000"))
        before = await _rows(conn, schema)
        assert await _key(conn, schema) == ["tenant_id", "usage_day", "model_id"]
        assert [r["cost_tier_name"] for r in before] == ["not_tier_routed"]
        assert await _route_key_indexes(conn, schema) == [
            "usage_by_model_day_tier_key"
        ]  # control for F2

        await conn.execute(_sql(_CONTRACT, schema))
        assert await _key(conn, schema) == [
            "tenant_id",
            "usage_day",
            "model_id",
            "cost_tier_name",
        ]  # F1
        assert await _route_key_indexes(conn, schema) == [
            "usage_by_model_day_pkey"
        ]  # F2
        assert await _rows(conn, schema) == before  # F4

        await conn.execute(_sql(_CONTRACT, schema))  # F3: a second run changes nothing
        assert await _key(conn, schema) == [
            "tenant_id",
            "usage_day",
            "model_id",
            "cost_tier_name",
        ]
        assert await _route_key_indexes(conn, schema) == ["usage_by_model_day_pkey"]
        assert await _rows(conn, schema) == before

        # After the migration: a new day splits by route (F5), and writes under either route never raise (F6).
        await _write(
            conn, schema, _call("b1", "2026-12-19", "tenant_overlay", 300, "0.003")
        )
        await _write(conn, schema, _call("b2", "2026-12-19", "local", 400, "0.000"))
        await _write(
            conn, schema, _call("b3", "2026-12-19", "tenant_overlay", 500, "0.005")
        )
        day = [
            r for r in await _rows(conn, schema) if str(r["usage_day"]) == "2026-12-19"
        ]
        assert [
            (r["cost_tier_name"], r["call_count"], r["input_tokens"]) for r in day
        ] == [
            ("local", 1, 400),
            ("tenant_overlay", 2, 800),
        ]
        assert sum(Decimal(str(r["cost_usd"])) for r in day) == Decimal("0.008")
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await conn.close()


async def test_a_held_table_makes_the_migration_fail_fast_and_change_nothing() -> None:
    conn = await _connect_or_skip()
    holder = await _connect_or_skip()
    schema = await _provision(conn)
    try:
        await _write(
            conn, schema, _call("h1", "2026-12-18", "tenant_overlay", 100, "0.001")
        )
        before = await _rows(conn, schema)
        tx = holder.transaction()
        await tx.start()
        await holder.execute(
            f"LOCK TABLE {schema}.usage_by_model_day IN ROW EXCLUSIVE MODE"
        )
        started = time.monotonic()
        with pytest.raises(asyncpg.exceptions.LockNotAvailableError):  # F7
            await asyncio.wait_for(conn.execute(_sql(_CONTRACT, schema)), timeout=30)
        assert time.monotonic() - started < 15
        await tx.rollback()
        assert await _key(conn, schema) == ["tenant_id", "usage_day", "model_id"]
        assert await _rows(conn, schema) == before
    finally:
        await holder.close()
        await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await conn.close()
