# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24874 on Postgres: the tenant totals rise by what the Runs list shows for a run.

The Runs list reads a run's cost from ``delegation_events.cost_usd`` and its saving from the latest ``savings_estimates`` row,
falling back to ``delegation_events.cost_savings_usd``. The totals summed only ``savings_estimates``, so a counted run with no
estimate row raised the run and token totals and left spend and savings at zero. The database is the INTEGRATION_POSTGRES_*
one CI configures; the module skips without one.
"""

from __future__ import annotations

import re
from uuid import UUID, uuid4

import asyncpg
import pytest

from omnimarket.handlers.tenant_projection_read.projection_reader import (
    SAVINGS_SQL,
    tenant_params,
)
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _connect_or_skip,
)

_UNCOUNTED = ["experiment"]
_TABLES = (
    "CREATE TABLE delegation_events (correlation_id text, tenant_id uuid, "
    "data_source text, tokens_input int, tokens_output int, cost_usd numeric, "
    "cost_savings_usd numeric, timestamp timestamptz DEFAULT now())",
    "CREATE TABLE savings_estimates (session_id text, tenant_id text, "
    "event_timestamp timestamptz DEFAULT now(), savings_usd numeric, "
    "local_cost_usd numeric)",
)


def _positional(sql: str, params: dict[str, object]) -> tuple[str, list[object]]:
    """The psycopg-style ``%(name)s`` query as an asyncpg ``$n`` one."""
    order: list[str] = []

    def bind(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in order:
            order.append(name)
        return f"${order.index(name) + 1}"

    text = re.sub(r"%\((\w+)\)s", bind, sql)
    return text, [params[name] for name in order]


async def _totals(conn: asyncpg.Connection, tenant: UUID) -> asyncpg.Record:
    sql, args = _positional(
        SAVINGS_SQL, tenant_params(tenant, uncounted_sources=_UNCOUNTED)
    )
    row = await conn.fetchrow(sql, *args)
    assert row is not None
    return row


async def _run(
    conn: asyncpg.Connection,
    tenant: UUID,
    *,
    cost: float,
    saved: float,
    source: str = "organic",
    estimate: bool = False,
) -> str:
    cid = str(uuid4())
    await conn.execute(
        "INSERT INTO delegation_events (correlation_id, tenant_id, data_source, "
        "tokens_input, tokens_output, cost_usd, cost_savings_usd) "
        "VALUES ($1, $2, $3, 100, 50, $4, $5)",
        cid,
        tenant,
        source,
        cost,
        saved,
    )
    if estimate:
        await conn.execute(
            "INSERT INTO savings_estimates (session_id, tenant_id, savings_usd, "
            "local_cost_usd) VALUES ($1, $2, $3, $4)",
            cid,
            str(tenant),
            saved,
            cost,
        )
    return cid


async def _schema(conn: asyncpg.Connection) -> str:
    name = f"omn24874_{uuid4().hex[:16]}"
    await conn.execute(f"CREATE SCHEMA {name}")
    await conn.execute(f"SET search_path TO {name}")
    for ddl in _TABLES:
        await conn.execute(ddl)
    return name


@pytest.mark.integration
async def test_a_run_with_no_estimate_row_raises_spend_and_savings() -> None:
    conn = await _connect_or_skip()
    schema = await _schema(conn)
    try:
        tenant = uuid4()
        before = await _totals(conn, tenant)
        await _run(conn, tenant, cost=0.00030915, saved=0.005643)
        after = await _totals(conn, tenant)
        assert after["delegation_runs"] - before["delegation_runs"] == 1
        assert after["total_tokens"] - before["total_tokens"] == 150
        assert after["total_spend_usd"] - before["total_spend_usd"] == pytest.approx(
            0.00030915
        )
        assert after["total_saved_usd"] - before["total_saved_usd"] == pytest.approx(
            0.005643
        )
    finally:
        await conn.execute("SET search_path TO public")
        await conn.execute(f"DROP SCHEMA {schema} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_run_with_an_estimate_row_is_counted_once() -> None:
    conn = await _connect_or_skip()
    schema = await _schema(conn)
    try:
        tenant = uuid4()
        await _run(conn, tenant, cost=0.0002, saved=0.003, estimate=True)
        totals = await _totals(conn, tenant)
        assert totals["total_spend_usd"] == pytest.approx(0.0002)
        assert totals["total_saved_usd"] == pytest.approx(0.003)
    finally:
        await conn.execute("SET search_path TO public")
        await conn.execute(f"DROP SCHEMA {schema} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_an_uncounted_source_and_another_tenant_add_nothing() -> None:
    conn = await _connect_or_skip()
    schema = await _schema(conn)
    try:
        tenant = uuid4()
        await _run(conn, tenant, cost=0.5, saved=0.7, source="experiment")
        await _run(conn, uuid4(), cost=0.5, saved=0.7)
        totals = await _totals(conn, tenant)
        assert totals["delegation_runs"] == 0
        assert totals["total_spend_usd"] == 0
        assert totals["total_saved_usd"] == 0
    finally:
        await conn.execute("SET search_path TO public")
        await conn.execute(f"DROP SCHEMA {schema} CASCADE")
        await conn.close()
