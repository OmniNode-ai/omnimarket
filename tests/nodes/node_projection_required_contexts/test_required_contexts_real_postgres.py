# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required-contexts write path against real Postgres (OMN-26316).

Builds a disposable schema carrying the table, retargets the writer's real statement at it and applies audits through
the real asyncpg adapter: a stand-in database cannot catch a column-type mismatch (a datetime bound as text, a JSON
column bound as a list). The pure fold lives in the writer module, so this path covers both. Skipped, as the host disk projection's proof is, when INTEGRATION_POSTGRES_PASSWORD is unset.
"""

from __future__ import annotations

import asyncio
import json
import os
from urllib.parse import quote_plus

import asyncpg
import pytest

from omnimarket.nodes.node_projection_required_contexts.handlers import (
    handler_required_contexts_writer as writer_module,
)

_SCHEMA = "omn26316_required_contexts"
_DDL = f"""
CREATE SCHEMA {_SCHEMA};
CREATE TABLE {_SCHEMA}.required_contexts (
    repo TEXT NOT NULL, branch TEXT NOT NULL, contexts JSONB NOT NULL DEFAULT '[]'::jsonb,
    audited_at TIMESTAMPTZ NOT NULL, audit_count INTEGER NOT NULL DEFAULT 1,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    projection_cursor BIGSERIAL, PRIMARY KEY (repo, branch)
);
"""


def _dsn_or_skip() -> str:
    secret = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not secret:
        pytest.skip(
            "INTEGRATION_POSTGRES_PASSWORD not set -- skipping the required-contexts write-path proof"
        )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(secret)}@{host}:{port}/{db}"


async def _roundtrip(dsn: str) -> tuple[int, int, list[str]]:
    from datetime import UTC, datetime

    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(_DDL)
        statement = writer_module._UPSERT.replace("omninode_internal.", f"{_SCHEMA}.")
        newer = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)
        older = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
        first = await conn.fetch(statement, "r", "dev", json.dumps(["A"]), newer)
        second = await conn.fetch(statement, "r", "dev", json.dumps(["B"]), older)
        row = await conn.fetchrow(
            f"SELECT contexts FROM {_SCHEMA}.required_contexts WHERE repo = 'r'"
        )
        assert row is not None
        return len(first), len(second), json.loads(row["contexts"])
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
def test_a_newer_audit_is_written_and_an_older_one_refused_by_the_database() -> None:
    first, second, contexts = asyncio.run(_roundtrip(_dsn_or_skip()))
    assert (first, second, contexts) == (1, 0, ["A"])
