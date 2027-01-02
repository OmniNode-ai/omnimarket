# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27064: a savings publish reads its own tenant's rows.

The savings writer republishes ``projection_delegation_savings`` and
``projection_cost_savings_overview`` for one tenant by reading each view with a
tenant predicate. Migration 105 lets that predicate reach the base tables, and
the steps after it (106, 107) restate both views on the same shape, so the
measurement runs on the definitions the whole line leaves behind.

Two things have to hold:

- every column of both views is the column the previous definition served, on a
  population with more runs than the recent lists keep, duplicate estimates,
  unpriced and estimated runs, several models and the house tenant spelled both
  ways. The previous definitions are created beside the new ones, so the oracle
  is the old SQL and not numbers typed here;
- at ``work_mem`` 4MB, the writer's own read writes no temporary blocks for a
  small tenant beside a large one, and fewer than before for the large one,
  both for a role that sees every row and for the writer's role under row level
  security. The old definitions are measured the same way, so a measurement that
  cannot see temporary blocks fails.

Without that line of steps the "new" views are the old ones and the block counts
fail, which is the failing control.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg
import pytest

from tests.test_omn17426_savings_aggregate_views_per_tenant import (
    _CONCURRENT_INDEX,
    _ENSURE_ROLES,
    _MIGRATION_NODES,
    _NODES,
    _PUBLIC_SCHEMA,
    HOUSE_SLUG,
    HOUSE_UUID,
    OVERVIEW,
    SAVINGS,
)

pytestmark = pytest.mark.integration

#: The line of steps that replaces the savings views, in apply order. The seed
#: holds no experiment run and no priced BYOK pair, so 106, 107 and 108 leave every
#: served value as the previous definitions served it.
_LINE = (
    "105_savings_views_read_one_tenant.sql",
    "106_savings_views_exclude_experiment.sql",
    "107_delegation_savings_byok_price.sql",
    "108_savings_views_match_experiment_by_customer.sql",
)
_OLD_SUFFIX = "_before"
_VIEWS = (SAVINGS, OVERVIEW)
#: The role the savings writer reads as; row level security applies to it.
_WRITER = "tenant_projection_writer"

LARGE = HOUSE_UUID
SMALL = uuid.UUID("b1111111-1111-4111-8111-111111111111")
ESTIMATE_ONLY = uuid.UUID("b2222222-2222-4222-8222-222222222222")

#: Enough rows that the old definitions spill at work_mem 4MB.
_LARGE_RUNS = 40_000
_SMALL_RUNS = 40

_SEED_EVENTS = """
INSERT INTO delegation_events (
    correlation_id, session_id, tenant_id, task_type, delegated_to, model_name,
    quality_gate_passed, cost_usd, cost_savings_usd, tokens_input, tokens_output,
    timestamp, created_at, cost_measurement_source, cost_tier_name,
    prompt_text, response_text
)
SELECT $1 || g, $1 || g, $2::uuid, 'research', 'local',
    (ARRAY['qwen', 'glm', 'vendor/model:free'])[1 + g % 3],
    g % 5 <> 0,
    CASE WHEN g % 7 = 0 THEN NULL ELSE 0.25 END,
    0.5,
    CASE WHEN g % 11 = 0 THEN 0 ELSE 100 END,
    CASE WHEN g % 11 = 0 THEN 0 ELSE 50 END,
    TIMESTAMPTZ '2026-12-01' + g * INTERVAL '1 second',
    TIMESTAMPTZ '2026-12-01' + g * INTERVAL '1 second',
    (ARRAY['metered', 'manifest_compute', 'no_cost_model', 'free_local'])[1 + g % 4],
    (ARRAY['local', 'cheap_cloud', 'claude'])[1 + g % 3],
    repeat(md5(g::text), 16), repeat(md5((g + 1)::text), 16)
FROM generate_series(1, $3::int) AS g
"""

# Every other run has an estimate, every tenth run a second newer one, and the
# last ten percent have no delegation event at all.
_SEED_ESTIMATES = """
INSERT INTO savings_estimates (
    event_timestamp, session_id, model_local, model_cloud_baseline,
    local_cost_usd, cloud_cost_usd, savings_usd, tenant_id, task_type,
    prompt_tokens, completion_tokens, usage_source, created_at, updated_at
)
SELECT at, $1 || g, 'qwen', 'baseline', 0.125, 0.5 * n, 0.5 * n - 0.125, $2,
    'research', 10, 10, (ARRAY['measured', 'estimated'])[1 + g % 2], at, at
FROM generate_series(1, $3::int) AS g
CROSS JOIN generate_series(1, 2) AS n
CROSS JOIN LATERAL (
    SELECT TIMESTAMPTZ '2026-12-01' + g * INTERVAL '1 second'
        + n * INTERVAL '1 millisecond' AS at
) AS stamp
WHERE (g % 2 = 0 OR g > $3::int * 9 / 10) AND (n = 1 OR g % 10 = 0)
"""


def _prepared(sql: str, *, suffix: str = "") -> str:
    sql = _PUBLIC_SCHEMA.sub("", _CONCURRENT_INDEX.sub("CREATE INDEX", sql))
    if suffix:
        for view in _VIEWS:
            sql = sql.replace(view, view + suffix)
    return sql


_MIGRATION_LOCK = "SELECT pg_advisory_lock(27064)"


def _migrations() -> list[Any]:
    return [
        migration
        for node in _MIGRATION_NODES
        for migration in sorted(
            (_NODES / node / "migrations").glob("*.sql"), key=lambda p: p.name
        )
    ]


@pytest.fixture
async def views(postgres_fixture: asyncpg.Connection) -> Any:
    conn = postgres_fixture
    schema = f"omn27064_{uuid.uuid4().hex[:12]}"
    # Two test processes granting on shared objects at once fail; the closing
    # connection releases the lock.
    await conn.execute(_MIGRATION_LOCK)
    await conn.execute(_ENSURE_ROLES)
    await conn.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    await conn.execute(f'SET search_path TO "{schema}", public')
    try:
        for migration in _migrations():
            if migration.name not in _LINE:
                await conn.execute(_prepared(migration.read_text("utf-8")))
        # The definitions in force before the line, kept beside the new views.
        for view in _VIEWS:
            definition = await conn.fetchval(
                "SELECT pg_get_viewdef($1::regclass, true)", view
            )
            await conn.execute(
                f"CREATE VIEW {view}{_OLD_SUFFIX} WITH (security_invoker = true)"
                f" AS {definition}"
            )
        for migration in _migrations():
            if migration.name in _LINE:
                await conn.execute(_prepared(migration.read_text("utf-8")))
        await conn.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO {_WRITER}')
        await conn.execute(
            f'GRANT SELECT ON ALL TABLES IN SCHEMA "{schema}" TO {_WRITER}'
        )
        for prefix, tenant, stored, runs in (
            ("large-", LARGE, str(LARGE), _LARGE_RUNS),
            # The house tenant's other spelling, merged into the same group.
            ("slug-", LARGE, HOUSE_SLUG, _SMALL_RUNS),
            ("small-", SMALL, str(SMALL), _SMALL_RUNS),
        ):
            await conn.execute(_SEED_EVENTS, prefix, tenant, runs)
            await conn.execute(_SEED_ESTIMATES, prefix, stored, runs)
        await conn.execute(_SEED_ESTIMATES, "only-", str(ESTIMATE_ONLY), _SMALL_RUNS)
        await conn.execute("ANALYZE delegation_events")
        await conn.execute("ANALYZE savings_estimates")
        yield conn
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _plain(value: Any) -> Any:
    """Sums of the same floats in another order differ in the last places."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


async def _served(conn: asyncpg.Connection, view: str, tenant: uuid.UUID) -> Any:
    row = await conn.fetchrow(f"SELECT * FROM {view} WHERE tenant_id = $1", str(tenant))
    assert row is not None, f"{view} has no row for {tenant}"
    served = dict(row)
    for column in ("sessions", "rows", "recent_runs", "warnings"):
        if isinstance(served.get(column), str):
            served[column] = json.loads(served[column])
    return _plain(served)


@pytest.mark.parametrize("view", _VIEWS)
async def test_every_served_column_is_what_the_previous_definition_served(
    views: asyncpg.Connection, view: str
) -> None:
    for tenant in (LARGE, SMALL, ESTIMATE_ONLY):
        # Every run has its own timestamp, so neither definition has a tie to
        # break differently.
        old = await _served(views, view + _OLD_SUFFIX, tenant)
        new = await _served(views, view, tenant)
        assert list(new) == list(old), "column names and order"
        assert new == old, f"{view} changed for {tenant}"


async def _temp_blocks(
    conn: asyncpg.Connection,
    view: str,
    tenant: uuid.UUID,
    *,
    role: str | None = None,
) -> int:
    """Temporary blocks written by the read the savings writer publishes from."""
    async with conn.transaction():
        if role is not None:
            await conn.execute(f"SET LOCAL ROLE {role}")
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
        await conn.execute("SET LOCAL work_mem = '4MB'")
        await conn.execute("SET LOCAL jit = off")
        plan = await conn.fetchval(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            f"SELECT $1::text AS snapshot_grain, agg.* FROM {view} agg "
            "WHERE agg.tenant_id = $2 LIMIT 1",
            "topic",
            str(tenant),
        )
    return int(json.loads(plan)[0]["Plan"]["Temp Written Blocks"])


@pytest.mark.parametrize("view", _VIEWS)
async def test_a_small_tenant_beside_a_large_one_writes_no_temporary_blocks(
    views: asyncpg.Connection, view: str
) -> None:
    before = await _temp_blocks(views, view + _OLD_SUFFIX, SMALL)
    assert before > 0, "positive control: the old definition spills"
    assert await _temp_blocks(views, view, SMALL) == 0


@pytest.mark.parametrize("view", _VIEWS)
async def test_the_large_tenant_writes_fewer_temporary_blocks_than_before(
    views: asyncpg.Connection, view: str
) -> None:
    before = await _temp_blocks(views, view + _OLD_SUFFIX, LARGE)
    after = await _temp_blocks(views, view, LARGE)
    assert before > 0, "positive control: the old definition spills"
    assert after < before, f"{view}: {after} temporary blocks, {before} before"


@pytest.mark.parametrize("view", _VIEWS)
async def test_under_row_level_security_the_writer_role_writes_less(
    views: asyncpg.Connection, view: str
) -> None:
    before = await _temp_blocks(views, view + _OLD_SUFFIX, LARGE, role=_WRITER)
    after = await _temp_blocks(views, view, LARGE, role=_WRITER)
    assert before > 0, "positive control: the old definition spills"
    assert after < before, f"{view}: {after} temporary blocks, {before} before"
    assert await _temp_blocks(views, view, SMALL, role=_WRITER) == 0
