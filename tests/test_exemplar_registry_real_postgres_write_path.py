# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21128: the exemplar registry writer against a real Postgres table.

The in-memory store of the golden chain accepts a bound value of any type. Only
a real server enforces the column types, the checks and the ordering guard, so
this drives ``handle`` over the writer's own asyncpg adapter, bound the way the
runtime binds it, against the node's migration in a disposable schema.

Signal: ``INTEGRATION_POSTGRES``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_exemplar_registry.handlers import (
    handler_exemplar_registry_writer as writer_module,
)
from tests.test_golden_chain_projection_exemplar_registry import (
    _T0,
    _computed,
    _decided,
    _deliver,
)

pytestmark = pytest.mark.integration

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_exemplar_registry/migrations"
    / "0000_create_exemplar_registry.sql"
)


def _dsn() -> str:
    secret = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not secret:
        pytest.skip("no Postgres password set for the OMN-21128 write-path gate")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    database = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    login = f"{quote_plus(user)}:{quote_plus(secret)}"
    return f"postgresql://{login}@{host}:{port}/{database}"


async def _run(dsn: str, sql: str) -> list[dict[str, Any]]:
    connection = await asyncpg.connect(dsn)
    try:
        return [dict(record) for record in await connection.fetch(sql)]
    finally:
        await connection.close()


async def _script(dsn: str, sql: str) -> None:
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(sql)
    finally:
        await connection.close()


@pytest.mark.integration
def test_the_writer_keeps_its_rows_in_a_real_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = _dsn()
    schema = f"omn21128_{uuid4().hex[:12]}"

    def isolated(sql: str) -> str:
        return sql.replace("omninode_internal", schema)

    for name in ("_SELECT_ROWS", "_UPSERT_ROW"):
        monkeypatch.setattr(writer_module, name, isolated(getattr(writer_module, name)))
    try:
        asyncio.run(
            _script(
                dsn,
                f"CREATE SCHEMA {schema};" + isolated(_MIGRATION.read_text()),
            )
        )
    except (OSError, asyncpg.PostgresConnectionError) as exc:
        pytest.skip(f"no reachable Postgres for the OMN-21128 write-path gate: {exc}")
    try:
        writer = writer_module.HandlerExemplarRegistryWriter()
        writer.bind_projection_database_url(dsn)
        first = _decided(_computed())
        later = _decided(
            _computed(_T0 + timedelta(hours=1), broken=("node_beta",), commit="c" * 40)
        )

        assert _deliver(writer, first)["rows_upserted"] == 2
        assert _deliver(writer, first)["rows_upserted"] == 0
        assert _deliver(writer, later)["rows_upserted"] == 2
        assert _deliver(writer, first)["rows_upserted"] == 0

        rows = asyncio.run(
            _run(
                dsn,
                "SELECT node_id, state, commit_sha, receipt IS NULL AS no_receipt, "
                "admission_event_id, observed_at "
                f"FROM {schema}.exemplar_registry ORDER BY node_id",
            )
        )
        assert [
            (r["node_id"], r["state"], r["commit_sha"], r["no_receipt"]) for r in rows
        ] == [
            ("node_alpha", "active", "c" * 40, False),
            ("node_beta", "deprecated", "a" * 40, True),
        ]
        assert {r["admission_event_id"] for r in rows} == {later.admission_event_id}
        assert {r["observed_at"] for r in rows} == {_T0 + timedelta(hours=1)}
    finally:
        asyncio.run(_script(dsn, f"DROP SCHEMA {schema} CASCADE"))
