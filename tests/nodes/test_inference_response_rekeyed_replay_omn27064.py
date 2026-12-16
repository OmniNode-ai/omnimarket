# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27064: 0001 replays over an inference-response table already re-keyed per tenant, on a scratch Postgres.

The cloud dev database held the table in its post-0002 shape (a row keyed 'omninode', no singleton check) with no ledger
row for 0001, so 0001's shape reconciliation re-added CHECK (singleton_key = 'global') and failed on that row. 0001 and
0002 are applied history elsewhere, so a lexical predecessor, 0000z, keeps the replay clean.
"""

from __future__ import annotations

from pathlib import Path

import asyncpg
import pytest

from tests.nodes.scratch_identity_postgres import scratch_empty_database

pytestmark = pytest.mark.unit

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_projection_delegation_inference_response/migrations"
)
_0000Z = _MIGRATIONS / "0000z_keep_tenant_rekeyed_shape_before_0001.sql"
_0001 = _MIGRATIONS / "0001_create_projection_delegation_inference_response_text.sql"
_0002 = _MIGRATIONS / "0002_inference_response_text_tenant_rekey.sql"
_TABLE = "projection_delegation_inference_response_text"
_LEDGER = """
CREATE SCHEMA platform_catalog;
CREATE TABLE platform_catalog.schema_migrations (
    migration_stream TEXT NOT NULL,
    domain TEXT NOT NULL,
    version TEXT NOT NULL,
    checksum TEXT NOT NULL
);
"""


async def _apply(conn: asyncpg.Connection, *paths: Path) -> None:
    for path in paths:
        await conn.execute(path.read_text(encoding="utf-8"))


async def test_0001_and_0002_replay_cleanly_over_the_rekeyed_shape() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _0001, _0002)  # the shape dev held: row keyed omninode
            assert await conn.fetchval(f"SELECT singleton_key FROM {_TABLE}") == (
                "omninode"
            )
            await _apply(conn, _0000Z, _0001, _0002)
            keys = [
                r["singleton_key"] for r in await conn.fetch(f"SELECT * FROM {_TABLE}")
            ]
            assert keys == ["omninode"]
            checks = await conn.fetchval(
                "SELECT count(*) FROM pg_constraint WHERE contype = 'c' "
                "AND conname LIKE '%singleton_key_check'"
            )
            assert checks == 0
        finally:
            await conn.close()


async def test_a_row_keyed_omninode_that_holds_data_is_refused() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _0001, _0002)
            await conn.execute(f"UPDATE {_TABLE} SET provisioned = TRUE")
            with pytest.raises(asyncpg.PostgresError, match="holds data"):
                await _apply(conn, _0000Z)
            await conn.execute(
                "ROLLBACK"
            )  # the migration's own BEGIN; psql would exit and roll back
            assert await conn.fetchval(f"SELECT count(*) FROM {_TABLE}") == 1
        finally:
            await conn.close()


async def test_nothing_changes_when_0001_is_recorded_as_applied() -> None:
    async with scratch_empty_database() as dsn:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_LEDGER)
            await _apply(conn, _0001, _0002)
            await conn.execute(
                "INSERT INTO platform_catalog.schema_migrations VALUES "
                "('node:node_projection_delegation_inference_response', 'tenant', "
                f"'node:node_projection_delegation_inference_response:{_0001.name}', 'x')"
            )
            await _apply(conn, _0000Z)
            assert await conn.fetchval(f"SELECT singleton_key FROM {_TABLE}") == (
                "omninode"
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM pg_constraint WHERE conname LIKE '%singleton_key_check'"
                )
                == 0
            )
        finally:
            await conn.close()
