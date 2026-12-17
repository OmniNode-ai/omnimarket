# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seven day windowed read answers inside two seconds on every exposure (OMN-27729).

The dashboard overview reads 7.3 s and 4.6 s (open-work row W328). This module
times the ``window=7d`` read of every exposure that declares a
``freshness_column``, on real PostgreSQL seeded with the same rows per
exposure, and requires each read under the 2 s goal. A text freshness column
(``metering_summary.as_of``) is the exposure whose windowed read and undated-row
count both cast every row.
"""

from __future__ import annotations

import asyncio
import time

import asyncpg
import pytest

from omnimarket.handlers import projection_read_page_window as window_module
from omnimarket.projection.discovery import parse_order_by_clauses
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.read_page import read_projection_page
from omnimarket.projection.table_reader import TableRowSource, build_window_query
from tests.test_omn21970_daily_and_cursor_real_postgres import (
    _Postgres,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres
from tests.test_omn24562_windowed_read_every_exposure_real_postgres import (
    _EXPOSURES,
    _TENANT,
    _provisioned,
)

pytestmark = pytest.mark.integration

GOAL_SECONDS = 2.0
FIXTURE_ROWS = 60_000
_GENERATED = {
    "uuid": "gen_random_uuid()",
    "text": "md5(random()::text)",
    "character varying": "md5(random()::text)",
    "integer": "(random() * 1000)::int",
    "bigint": "(random() * 1000)::bigint",
    "smallint": "1",
    "numeric": "random() * 100",
    "double precision": "random()",
    "real": "random()",
    "boolean": "true",
    "jsonb": "'{}'::jsonb",
    "json": "'{}'::json",
    "date": "current_date",
}
# Values a CHECK constraint of an exposure needs; every other column is random.
_CONSTRAINED = {
    "window_kind": "'day'",
    "baseline_model": "'fixture'",
    "baseline_state": "'resolved'",
}


async def _drop_check_constraints(
    conn: asyncpg.Connection, schema: str, table: str
) -> None:
    """Timing needs rows, not business-valid ones: the generic seeder cannot satisfy CHECKs."""
    names = await conn.fetch(
        "SELECT conname FROM pg_constraint "
        "WHERE contype = 'c' AND conrelid = format('%I.%I', $1::text, $2::text)::regclass",
        schema,
        table,
    )
    for row in names:
        await conn.execute(
            f'ALTER TABLE {schema}.{table} DROP CONSTRAINT "{row["conname"]}"'
        )


async def _seed(
    conn: asyncpg.Connection,
    schema: str,
    table: str,
    tenant: str | None,
    tenant_column: str | None,
    freshness_column: str | None,
) -> None:
    """``FIXTURE_ROWS`` rows spread over the last 30 days, freshness in that spread."""
    if await conn.fetchval(
        "SELECT relkind FROM pg_class WHERE oid = format('%I.%I', $1::text, $2::text)::regclass",
        schema,
        table,
    ) not in ("r", "p"):
        return  # a view reads the base tables the other exposures of the node seed
    columns = await conn.fetch(
        "SELECT column_name, data_type, column_default FROM information_schema.columns "
        "WHERE table_schema = $1 AND table_name = $2",
        schema,
        table,
    )
    names: list[str] = []
    values: list[str] = []
    for col in columns:
        name, kind = col["column_name"], col["data_type"]
        if col["column_default"] and "nextval" in col["column_default"]:
            continue
        instant = "now() - random() * interval '30 days'"
        if name == tenant_column and tenant is not None:
            expr = f"'{tenant}'"
        elif name == freshness_column and kind in ("text", "character varying"):
            expr = f"to_char(({instant}) AT TIME ZONE 'utc', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"
        elif name == freshness_column or kind.startswith("timestamp"):
            expr = instant
        elif name in _CONSTRAINED:
            expr = _CONSTRAINED[name]
        elif kind in _GENERATED:
            expr = _GENERATED[kind]
        else:
            continue
        names.append(f'"{name}"')
        values.append(expr)
    if not names:
        return
    await conn.execute(
        f"INSERT INTO {schema}.{table} ({', '.join(names)}) "
        f"SELECT {', '.join(values)} FROM generate_series(1, {FIXTURE_ROWS}) "
        "ON CONFLICT DO NOTHING"
    )
    await conn.execute(f"ANALYZE {schema}.{table}")


@pytest.mark.asyncio
@pytest.mark.parametrize("node", sorted(_EXPOSURES))
async def test_every_exposure_answers_the_7d_windowed_read_inside_two_seconds(
    postgres: _Postgres, node: str
) -> None:
    tables = tuple(cfg.table for cfg in _EXPOSURES[node])
    async with _provisioned(postgres, node, tables) as schema:
        admin = await asyncpg.connect(**postgres.connect_kwargs())
        try:
            for cfg in _EXPOSURES[node]:
                await _drop_check_constraints(admin, schema, cfg.table)
                await _seed(
                    admin,
                    schema,
                    cfg.table,
                    _TENANT,
                    cfg.tenant_column,
                    cfg.freshness_column,
                )
                scoped = cfg.model_copy(
                    update={"relation_schema": schema, "bus_backed": True}
                )
                source = TableRowSource.for_database_url(postgres.dsn(schema))
                try:
                    started = time.perf_counter()
                    await read_projection_page(
                        cfg.topic,
                        topic_map={cfg.topic: scoped},
                        source=source,
                        tenant=_TENANT if cfg.tenant_column else None,
                        window="7d",
                    )
                    elapsed = time.perf_counter() - started
                finally:
                    await source.close()
                assert elapsed < GOAL_SECONDS, (cfg.topic, round(elapsed, 2))
        finally:
            await admin.close()


class _SlowCounter:
    """A row source whose undated-row count outlives any page budget."""

    async def undated_window_rows(self, cfg: object, *, tenant_id: str | None) -> int:
        await asyncio.sleep(30)
        return 7


@pytest.mark.asyncio
async def test_the_undated_row_count_never_holds_the_page_past_its_budget() -> None:
    """The count is advisory, so a slow one is left out rather than waited for."""
    started = time.perf_counter()
    body = await window_module.window_page(_SlowCounter(), object(), None, "7d", [1])
    assert time.perf_counter() - started < GOAL_SECONDS
    assert body is not None
    assert body["rows_read"] == 1
    assert "undated_rows" not in body


def test_metering_summary_text_window_read_prefilters_before_the_cast() -> None:
    """The text freshness column is bounded lexically ahead of its range-checked cast.

    Wall time is hardware bound, so this pins the statement itself: at the merge
    base the windowed query carries no lexical bound on ``as_of``.
    """
    columns = ("tenant_id", "as_of")
    cfg = ProjectionTableConfig(
        topic="onex.snapshot.projection.metering_summary.v1",
        table="metering_summary",
        schema_name="omnidash_analytics",
        relation_schema="omninode_internal",
        columns=columns,
        order_by="as_of DESC",
        order_by_spec=parse_order_by_clauses("as_of DESC", columns),
        freshness_column="as_of",
        limit=50,
        bus_backed=True,
        key_columns=("tenant_id",),
    )
    query = build_window_query(
        cfg,
        order_spec=cfg.order_by_spec,
        tenant_id=None,
        window_seconds=7 * 86400,
        window_type="text",
    )
    assert '"as_of" >= to_char(' in query.sql
