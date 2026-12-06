# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""POST /v1/auth/provision against the real Postgres store: retries leave exactly one tenant row.

The throwaway database mirrors the tenants columns the store touches and the unique partial
index on created_by_sub, so no shared schema is touched. Needs INTEGRATION_POSTGRES_PASSWORD
(skips without it, like the gateway's proof).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.nodes.node_auth_provision_effect.handlers.postgres_store import (
    PostgresProvisionStore,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.slug import slug_candidates

pytestmark = pytest.mark.integration

_DDL = """
CREATE TABLE tenants (
    tenant_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_slug text NOT NULL UNIQUE, slug text, name text, owner_email text,
    created_by_sub text, provisioning_state text NOT NULL
);
CREATE UNIQUE INDEX tenants_created_by_sub ON tenants (created_by_sub) WHERE created_by_sub IS NOT NULL;
"""


def _dsn(database: str) -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        pytest.skip(
            "INTEGRATION_POSTGRES_PASSWORD not set -- skipping provision DB proof"
        )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{database}"


@pytest.fixture
async def database() -> AsyncIterator[str]:
    name = f"provision_22160_{uuid4().hex[:12]}"
    try:
        admin = await asyncpg.connect(
            _dsn(os.environ.get("INTEGRATION_POSTGRES_DB", "postgres"))
        )
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no reachable Postgres for provision proof: {exc}")
        return
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
        conn = await asyncpg.connect(_dsn(name))
        try:
            await conn.execute(_DDL)
        finally:
            await conn.close()
        yield _dsn(name)
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def test_ten_concurrent_retries_leave_one_tenant_row(database: str) -> None:
    async def dsn() -> str:
        return database

    store = PostgresProvisionStore(dsn_resolver=dsn, max_pool_size=10)
    subject = ModelBearerSubject(sub="kc-sub-int", email="dana@example.com")
    try:
        rows = await asyncio.gather(
            *[
                store.get_or_create(
                    subject, slug_candidates(subject.sub, subject.email)
                )
                for _ in range(10)
            ]
        )
        assert len({r.tenant_id for r in rows}) == 1
        conn = await asyncpg.connect(database)
        try:
            assert await conn.fetchval("SELECT count(*) FROM tenants") == 1
        finally:
            await conn.close()
    finally:
        pool = store._pool
        if pool is not None:
            await pool.close()
