# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-runs route against a real PostgreSQL, read as a role that is not a superuser (OMN-27589, AC19).

The claims table is the delegation node's own migration. Claims that are open, closed by their own row, closed by
their terminal slot, and side rows are planted; connections with known application names are held open while the route
is read. Every expectation is a count, so a route that answers zero for a read it could not make fails here.

The server is the CI-provisioned INTEGRATION_POSTGRES_* one when it answers, else a private cluster
(``scratch_empty_database``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx
import pytest
import yaml
from psycopg2.extensions import make_dsn

from tests.nodes.scratch_identity_postgres import scratch_empty_database

_NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
_DELEGATE = _NODES / "node_delegate_skill_orchestrator"
_TABLE = "omninode_internal.delegate_skill_command_claims"
_PATH = "/projection-api/v1/runtime/open-runs"
_ROLE_SECRET = "omn27589-throwaway"  # a role this test creates and drops


@asynccontextmanager
async def _claims_database(*, grant: bool = True) -> AsyncIterator[tuple[str, str]]:
    """Yield ``(admin_dsn, reader_dsn)`` for a fresh database holding the claims table."""
    role = f"omn27589_reader_{uuid4().hex[:12]}"
    async with scratch_empty_database() as admin_dsn:
        admin = await asyncpg.connect(admin_dsn)
        try:
            await admin.execute("CREATE SCHEMA omninode_internal")
            await admin.execute(
                (
                    _DELEGATE / "migrations" / "0001_delegate_skill_command_claims.sql"
                ).read_text(encoding="utf-8")
            )
            await admin.execute(
                f"CREATE ROLE {role} LOGIN NOSUPERUSER PASSWORD '{_ROLE_SECRET}'"
            )
            await admin.execute(f"GRANT USAGE ON SCHEMA omninode_internal TO {role}")
            if grant:
                await admin.execute(f"GRANT SELECT ON {_TABLE} TO {role}")
            try:
                yield admin_dsn, make_dsn(admin_dsn, user=role, password=_ROLE_SECRET)
            finally:
                await admin.execute(f"DROP OWNED BY {role}")
                await admin.execute(f"DROP ROLE {role}")
        finally:
            await admin.close()


async def _plant(admin_dsn: str, rows: list[tuple[str, str]]) -> None:
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.executemany(
            f"INSERT INTO {_TABLE} (delivery_id, claimed_at, terminal_json) "
            "VALUES ($1, '2026-01-01T00:00:00+00:00', $2)",
            rows,
        )
    finally:
        await conn.close()


async def _get() -> httpx.Response:
    from omnimarket.nodes.node_projection_query_api_effect.ports.asgi_app import (
        create_app,
    )

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(_PATH)


@pytest.mark.integration
async def test_the_route_counts_open_claims_and_connections_per_application(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_one, open_handed_back, closed, closed_by_slot = (
        str(uuid4()) for _ in range(4)
    )
    first, second = f"member-a-{uuid4().hex[:8]}", f"member-b-{uuid4().hex[:8]}"
    async with _claims_database() as (admin_dsn, reader_dsn):
        await _plant(
            admin_dsn,
            [
                (open_one, ""),
                (open_handed_back, ""),
                (closed, '{"data": {}}'),
                (closed_by_slot, ""),
                (f"slot:{closed_by_slot}", '{"data": {}}'),
                (f"reap:{open_one}", "{}"),
                (f"back:{open_handed_back}:1", ""),
                (f"taken:{open_handed_back}:1", ""),
            ],
        )
        held = [
            await asyncpg.connect(admin_dsn, server_settings={"application_name": name})
            for name in (first, first, second)
        ]
        try:
            monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", reader_dsn)
            response = await _get()
        finally:
            for conn in held:
                await conn.close()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["open_command_claims"] == 2
    by_name = {
        row["application_name"]: row["connections"] for row in body["connections"]
    }
    # Held by another user than the reader, so this also shows the names are visible to it.
    assert by_name[first] == 2
    assert by_name[second] == 1


@pytest.mark.integration
async def test_a_claims_table_the_role_cannot_read_is_a_named_refusal_not_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _claims_database(grant=False) as (_, reader_dsn):
        monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", reader_dsn)
        response = await _get()

    assert response.status_code == 503, response.text
    assert response.json()["error"] == "runtime_counts_unreadable"
    assert "open_command_claims" not in response.json()


@pytest.mark.integration
def test_the_route_reads_the_claims_table_the_delegation_node_declares() -> None:
    query = yaml.safe_load(
        (_NODES / "node_projection_query_api_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    owner = yaml.safe_load((_DELEGATE / "contract.yaml").read_text(encoding="utf-8"))
    counts = next(
        route["counts"]
        for route in query["query_routes"]
        if route["id"] == "runtime_open_runs"
    )
    declared = {
        f"{table['schema']}.{table['name']}" for table in owner["db_io"]["db_tables"]
    }
    assert counts["claims_relation"] in declared
