# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real PostgreSQL proof of the tenant delegations read's per-run savings_method and tokens.

Runs the reader's own RECENT_DELEGATIONS_SQL against an owned container holding
the two projection tables with the columns the query touches. A run with a
persisted savings row reports that row's method; a run with none reports
``unrecorded``; tokens are the run's input plus output. Never a shared database.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from omnimarket.handlers.tenant_projection_read.projection_reader import (
    AnalyticsTenantProjectionReader,
)
from tests.test_omn18147_delegation_completed_using_rls import _LocalPostgres
from tests.test_omn18147_delegation_completed_using_rls import (
    local_postgres as local_postgres,
)

TENANT = UUID("11111111-1111-4111-8111-111111111111")
OTHER = UUID("22222222-2222-4222-8222-222222222222")

DDL = """
CREATE TABLE delegation_events (
  correlation_id text, tenant_id uuid, task_type text, delegated_to text,
  quality_gate_passed boolean, cost_usd double precision,
  cost_savings_usd double precision, tokens_input int, tokens_output int,
  data_source text, timestamp timestamptz);
CREATE TABLE savings_estimates (
  id bigserial, session_id text, tenant_id text, savings_usd double precision,
  savings_method text, event_timestamp timestamptz, updated_at timestamptz);
"""


class _AsyncpgRunner:
    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    async def run_query(
        self, sql: str, params: Any = None, *, tenant_id: Any = None
    ) -> list[dict[str, Any]]:
        names: list[str] = []

        def slot(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in names:
                names.append(name)
            return f"${names.index(name) + 1}"

        text = re.sub(r"%\((\w+)\)s", slot, sql)
        rows = await self._conn.fetch(text, *[params[n] for n in names])
        return [dict(r) for r in rows]


@pytest.mark.integration
async def test_recent_run_carries_persisted_method_unrecorded_and_tokens(
    local_postgres: _LocalPostgres,
) -> None:
    conn = await asyncpg.connect(
        user="postgres",
        database=local_postgres.database,
        host=local_postgres.host,
        port=local_postgres.port,
        ssl=False,
    )
    try:
        await conn.execute(DDL)
        when = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
        for cid, tenant, minute in (
            ("run-measured", TENANT, 3),
            ("run-bare", TENANT, 2),
            ("run-other-tenant", OTHER, 1),
        ):
            await conn.execute(
                "INSERT INTO delegation_events VALUES ($1,$2,'summarization','qwen',"
                "true,0.01,0.02,100,40,'real',$3)",
                cid,
                tenant,
                when.replace(minute=minute),
            )
        await conn.execute(
            "INSERT INTO savings_estimates (session_id, tenant_id, savings_usd,"
            " savings_method, event_timestamp, updated_at)"
            " VALUES ('run-measured', $1, 0.5, 'measured', $2, $2)",
            str(TENANT),
            when,
        )
        rows = await AnalyticsTenantProjectionReader(
            _AsyncpgRunner(conn), uncounted_data_sources=("experiment",)
        ).read_recent_delegations(TENANT, 5)
    finally:
        await conn.close()
    assert [(r.run_id, r.savings_method, r.tokens, r.saved_usd) for r in rows] == [
        ("run-measured", "measured", 140, 0.5),
        ("run-bare", "unrecorded", 140, 0.02),
    ]
