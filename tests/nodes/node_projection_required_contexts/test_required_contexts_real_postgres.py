# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required-contexts write path against real Postgres (OMN-26316).

Applies the node's create migration in a disposable schema, retargets the writer's real statement at it and applies
audits over a real asyncpg connection: a stand-in database cannot catch a column-type mismatch (a datetime bound as text, a JSON
column bound as a list). The pure fold lives in the writer module, so this path covers both. Skipped, as the host disk projection's proof is, when INTEGRATION_POSTGRES_PASSWORD is unset.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from urllib.parse import quote_plus

import asyncpg
import pytest

from omnimarket.nodes.node_projection_required_contexts.handlers import (
    handler_required_contexts_writer as writer_module,
)
from omnimarket.nodes.node_required_contexts_read_compute.handlers import (
    source_required_contexts_projection as source_module,
)

_SCHEMA = "omn26316_required_contexts"
_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_required_contexts/migrations"
    / "0001_required_contexts.sql"
)


def _scoped(statement: str) -> str:
    """A real statement, retargeted at the disposable fixture schema."""
    return statement.replace("omninode_internal.", f"{_SCHEMA}.")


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
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        ddl = _scoped(_MIGRATION.read_text(encoding="utf-8"))
        await conn.execute(ddl)
        # The runner may replay a file whose ledger row was lost.
        await conn.execute(ddl)
        statement = _scoped(writer_module._UPSERT)
        newer = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)
        older = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
        first = await conn.fetch(statement, "r", "dev", json.dumps(["A"]), newer)
        second = await conn.fetch(statement, "r", "dev", json.dumps(["B"]), older)
        row = await conn.fetchrow(_scoped(source_module._SELECT))
        assert row is not None
        return len(first), len(second), json.loads(row["contexts"])
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
def test_a_newer_audit_is_written_and_an_older_one_refused_by_the_database() -> None:
    first, second, contexts = asyncio.run(_roundtrip(_dsn_or_skip()))
    assert (first, second, contexts) == (1, 0, ["A"])
