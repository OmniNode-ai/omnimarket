# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27064: 0010 applies over the four dashboard views in an older column shape, on a scratch Postgres.

The cloud dev update Job failed on 0010 with "cannot drop columns from view": CREATE OR REPLACE VIEW cannot drop a
column of an existing view. 0010 is applied history elsewhere (its checksum is declared in the forward-migration
manifest), so the fix is a lexical predecessor, 0009b, that drops the stale views while 0010 is not recorded as applied.
Every test applies the node's migrations in file order, the way the runner does, against a database made to look like dev.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

from tests.nodes.scratch_identity_postgres import scratch_empty_database

pytestmark = pytest.mark.unit

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_projection_delegation/migrations"
)
_0010 = "0010_create_delegation_dashboard_projection_views.sql"
_VIEWS = (
    "projection_delegation_summary",
    "projection_delegation_model_routing",
    "projection_delegation_quality_gate",
    "projection_delegation_token_usage",
)
# The summary view the dev database held: 0010's fifteen columns plus one more, so CREATE OR REPLACE would have to drop a
# column, which is the refusal the dev update Job hit. The other three differ from 0010 in their first column.
_STALE_SUMMARY = """
CREATE VIEW projection_delegation_summary AS SELECT
    1::int AS "totalDelegations", 0::float AS "qualityGatePassRate", 0::int AS "qualityGatePassed",
    0::int AS "qualityGateTotal", 0::float AS "totalSavingsUsd", 0::float AS "avgLatencyMs",
    0::float AS "latestEventAt", 0::int AS total_events, 0::int AS quality_passed_count,
    0::int AS quality_failed_count, 0::float AS avg_latency_ms, 0::float AS latest_event_at,
    '[]'::jsonb AS "byTaskType", '[]'::jsonb AS "byModel", now() AS latest_projection_updated_at,
    1::int AS legacy_column;
"""
_STALE_VIEWS = _STALE_SUMMARY + "\n".join(
    f"CREATE VIEW {view} AS SELECT 1::int AS legacy_column;"
    for view in _VIEWS
    if view != "projection_delegation_summary"
)
_LEDGER = """
CREATE SCHEMA platform_catalog;
CREATE TABLE platform_catalog.schema_migrations (
    migration_stream TEXT NOT NULL,
    domain TEXT NOT NULL,
    version TEXT NOT NULL,
    checksum TEXT NOT NULL
);
"""


def _before_0010() -> list[Path]:
    return sorted(p for p in _MIGRATIONS.glob("*.sql") if p.name < _0010)


def _sql(path: Path) -> str:
    # The embedded server carries no pgcrypto; gen_random_uuid is built in from PostgreSQL 13.
    return path.read_text(encoding="utf-8").replace(
        "CREATE EXTENSION IF NOT EXISTS pgcrypto;", ""
    )


async def _apply(conn: asyncpg.Connection, paths: list[Path]) -> None:
    for path in paths:
        await conn.execute(_sql(path))


async def _view_columns(conn: asyncpg.Connection, view: str) -> list[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = $1 ORDER BY ordinal_position",
        view,
    )
    return [row["column_name"] for row in rows]


async def test_0010_applies_over_older_view_shape_when_it_is_not_recorded() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _before_0010()[:-1])
            await conn.execute(_STALE_VIEWS)
            await _apply(conn, _before_0010()[-1:])
            await conn.execute(_sql(_MIGRATIONS / _0010))
            for view in _VIEWS:
                assert "legacy_column" not in await _view_columns(conn, view)
            assert "totalDelegations" in await _view_columns(
                conn, "projection_delegation_summary"
            )
        finally:
            await conn.close()


async def test_views_are_left_alone_when_0010_is_recorded_as_applied() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _before_0010())
            await conn.execute(_sql(_MIGRATIONS / _0010))
            await conn.execute(
                "INSERT INTO platform_catalog.schema_migrations VALUES "
                "('node:node_projection_delegation', 'tenant', "
                f"'node:node_projection_delegation:{_0010}', 'x')"
            )
            before = {v: await _view_columns(conn, v) for v in _VIEWS}
            await conn.execute(
                _sql(_MIGRATIONS / "0009b_drop_stale_delegation_dashboard_views.sql")
            )
            assert {v: await _view_columns(conn, v) for v in _VIEWS} == before
            assert all(before.values())
        finally:
            await conn.close()


async def test_a_dependent_view_is_refused_and_never_cascaded() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _before_0010()[:-1])
            await conn.execute(_STALE_VIEWS)
            await conn.execute(
                "CREATE VIEW downstream_of_summary AS "
                "SELECT legacy_column FROM projection_delegation_summary"
            )
            with pytest.raises(asyncpg.PostgresError, match="downstream_of_summary"):
                await _apply(conn, _before_0010()[-1:])
            await conn.execute(
                "ROLLBACK"
            )  # the migration's own BEGIN; psql would exit and roll back
            assert await _view_columns(conn, "downstream_of_summary") == [
                "legacy_column"
            ]
            assert "legacy_column" in await _view_columns(
                conn, "projection_delegation_summary"
            )
        finally:
            await conn.close()


async def test_a_role_that_cannot_read_the_ledger_leaves_the_views_alone() -> None:
    """A NOSUPERUSER role with no USAGE on platform_catalog cannot tell whether 0010 ran.

    The real-Postgres fixtures apply the whole migration set under such a role, in a database where an earlier test
    already created the ledger schema; 0009b must not raise "permission denied for schema platform_catalog" there.
    """
    role = f"omn27064_{uuid4().hex[:12]}"
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _before_0010()[:-1])
            await conn.execute(_STALE_VIEWS)
            await conn.execute(
                f"CREATE ROLE {role} NOSUPERUSER NOLOGIN; "
                f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}; "
                f"GRANT USAGE ON SCHEMA public TO {role}"
            )
            before = {v: await _view_columns(conn, v) for v in _VIEWS}
            await conn.execute(f"SET ROLE {role}")
            await conn.execute(
                _sql(_MIGRATIONS / "0009b_drop_stale_delegation_dashboard_views.sql")
            )
            await conn.execute("RESET ROLE")
            assert {v: await _view_columns(conn, v) for v in _VIEWS} == before
        finally:
            await conn.execute("RESET ROLE")
            await conn.execute(f"DROP OWNED BY {role}")
            await conn.execute(f"DROP ROLE {role}")
            await conn.close()
