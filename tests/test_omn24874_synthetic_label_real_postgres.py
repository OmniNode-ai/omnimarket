# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24874: a synthetic run keeps data_source experiment when a later terminal has no provenance, on real Postgres.

Uses the full migration chain and the existing PostgreSQL availability policy: the connection comes from the
INTEGRATION_POSTGRES_* variables through the OMN-15909 gate's ``_base_dsn``, and the test skips when none is reachable.
"""

from __future__ import annotations

import asyncio

import pytest

from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import PROJECTION_TENANT_SLUG, PROJECTION_TENANT_UUID
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _MIGRATIONS_DIR,
    _base_dsn,
    _provisioned_runner,
)
from tests.unit.projection.test_delegation_data_source_experiment_omn19448 import (
    recorded_terminal,
)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["sync", "async"])
async def test_experiment_survives_a_later_terminal_without_provenance(
    writer: str,
) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        registry_migration = (
            _MIGRATIONS_DIR.parent.parent
            / "node_projection_tenant_registry/migrations/0000_create_tenant_registry_mirror.sql"
        )
        await conn.execute(registry_migration.read_text())
        await conn.execute(
            "INSERT INTO tenant_registry_mirror (tenant_slug, tenant_uuid, status) "
            "VALUES ($1, $2, 'active')",
            PROJECTION_TENANT_SLUG,
            PROJECTION_TENANT_UUID,
        )
        first = recorded_terminal("synthetic")
        first["tenant_id"] = str(PROJECTION_TENANT_UUID)
        cid = first["correlation_id"]
        later = {k: v for k, v in first.items() if k != "provenance"}
        for offset, payload in enumerate((first, later)):
            if writer == "async":
                assert await runner.project_event(
                    runner._topic_delegate_skill_completed,
                    payload,
                    MessageMeta(partition=0, offset=offset, fallback_id=cid),
                )
            else:
                db = PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)
                await asyncio.to_thread(
                    HandlerProjectionDelegation().handle, {**payload, "_db": db}
                )
        assert (
            await conn.fetchval(
                "SELECT data_source FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            == "experiment"
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_experiment_survives_a_write_that_skipped_the_keep_step() -> None:
    """A second terminal that read the row before the first was written still cannot store real over experiment."""
    async with _provisioned_runner() as (runner, conn, _schema):
        registry_migration = (
            _MIGRATIONS_DIR.parent.parent
            / "node_projection_tenant_registry/migrations/0000_create_tenant_registry_mirror.sql"
        )
        await conn.execute(registry_migration.read_text())
        await conn.execute(
            "INSERT INTO tenant_registry_mirror (tenant_slug, tenant_uuid, status) "
            "VALUES ($1, $2, 'active')",
            PROJECTION_TENANT_SLUG,
            PROJECTION_TENANT_UUID,
        )
        first = recorded_terminal("synthetic")
        first["tenant_id"] = str(PROJECTION_TENANT_UUID)
        cid = first["correlation_id"]
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            first,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        await runner._dynamic_upsert(
            table=runner._table_delegation,
            conflict_key="tenant_id,correlation_id",
            row={
                "correlation_id": cid,
                "tenant_id": str(PROJECTION_TENANT_UUID),
                "data_source": "real",
            },
            tenant=str(PROJECTION_TENANT_UUID),
        )
        assert (
            await conn.fetchval(
                "SELECT data_source FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            == "experiment"
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_stored_real_row_still_takes_an_experiment_label() -> None:
    """The statement guard only protects experiment: an experiment write over a real row still lands."""
    async with _provisioned_runner() as (runner, conn, _schema):
        registry_migration = (
            _MIGRATIONS_DIR.parent.parent
            / "node_projection_tenant_registry/migrations/0000_create_tenant_registry_mirror.sql"
        )
        await conn.execute(registry_migration.read_text())
        await conn.execute(
            "INSERT INTO tenant_registry_mirror (tenant_slug, tenant_uuid, status) "
            "VALUES ($1, $2, 'active')",
            PROJECTION_TENANT_SLUG,
            PROJECTION_TENANT_UUID,
        )
        first = recorded_terminal()
        first["tenant_id"] = str(PROJECTION_TENANT_UUID)
        cid = first["correlation_id"]
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            first,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        await runner._dynamic_upsert(
            table=runner._table_delegation,
            conflict_key="tenant_id,correlation_id",
            row={
                "correlation_id": cid,
                "tenant_id": str(PROJECTION_TENANT_UUID),
                "data_source": "experiment",
            },
            tenant=str(PROJECTION_TENANT_UUID),
        )
        assert (
            await conn.fetchval(
                "SELECT data_source FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            == "experiment"
        )
