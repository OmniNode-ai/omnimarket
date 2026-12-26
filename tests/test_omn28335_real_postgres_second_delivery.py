# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28335: on real Postgres, a record the two totals writers read twice adds nothing.

The unit tests run the upsert against a stand-in. This one applies each node's own
migrations to a throwaway schema and writes through ``AsyncpgAdapter``, so the array
column, the append and the WHERE of the conflict arm are judged by the database.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_cost_by_repo.handlers.handler_cost_by_repo import (
    CostByRepoProjectionRunner,
)
from omnimarket.nodes.node_projection_skill_executions.handlers.handler_skill_executions import (
    SkillExecutionsProjectionRunner,
)
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta
from tests.helpers.isolated_schema_sql import for_isolated_schema

_NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
_ROLE_SQL = """
DO $$
BEGIN
  CREATE ROLE app_dashboard WITH NOLOGIN NOSUPERUSER NOBYPASSRLS;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END;
$$;
"""


def _dsn() -> str:
    env = os.environ
    secret = env.get("INTEGRATION_POSTGRES_PASSWORD") or env.get("POSTGRES_PASSWORD")
    if not secret:
        pytest.skip("no INTEGRATION_POSTGRES password -- skipping real-Postgres test")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    login = f"{quote_plus(user)}:{quote_plus(secret)}"
    return f"postgresql://{login}@{host}:{port}/{db}"


async def _connect_or_skip(dsn: str) -> asyncpg.Connection:
    try:
        return await asyncpg.connect(dsn)
    except (OSError, asyncpg.PostgresError) as exc:
        raise pytest.skip.Exception(f"no reachable Postgres: {exc}") from exc


@pytest.mark.integration
@pytest.mark.parametrize(
    ("runner_class", "node", "table", "total", "one", "record"),
    [
        pytest.param(
            CostByRepoProjectionRunner,
            "node_projection_cost_by_repo",
            "cost_by_repo_snapshots",
            "total_tokens",
            150,
            {"repo": "r", "cost_usd": "0.25", "total_tokens": 150},
            id="cost_by_repo",
        ),
        pytest.param(
            SkillExecutionsProjectionRunner,
            "node_projection_skill_executions",
            "skill_execution_snapshots",
            "completed_count",
            1,
            {"skill_name": "k", "repo_id": "r", "status": "success"},
            id="skill_executions",
        ),
    ],
)
async def test_second_delivery_adds_nothing_on_real_postgres(
    runner_class: type[BaseProjectionRunner],
    node: str,
    table: str,
    total: str,
    one: int,
    record: dict[str, object],
) -> None:
    dsn = _dsn()
    schema = f"omn28335_{uuid4().hex[:16]}"
    admin = await _connect_or_skip(dsn)
    pool = None
    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        await admin.execute(f"SET search_path TO {schema}, public")
        await admin.execute(_ROLE_SQL)
        for migration in sorted((_NODES / node / "migrations").glob("*.sql")):
            await admin.execute(for_isolated_schema(migration.read_text("utf-8")))
        pool = await asyncpg.create_pool(
            dsn, server_settings={"search_path": f"{schema},public"}
        )
        adapter = AsyncpgAdapter(dsn=dsn)
        adapter._pool = pool
        runner = runner_class()
        runner._db = adapter
        data = {**record, "emitted_at": "2026-06-30T12:00:00+00:00"}
        topic = runner.topics[-1]

        seen: list[int] = []
        for offset in (1, 1, 2, 1):
            meta = MessageMeta(
                partition=0, offset=offset, fallback_id=f"0:{offset}", topic=topic
            )
            await runner.project_event(topic, dict(data), meta)
            seen.append(await admin.fetchval(f"SELECT {total} FROM {table}"))

        assert seen == [one, one, one * 2, one * 2]
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute("SET search_path TO public")
        await admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin.close()
