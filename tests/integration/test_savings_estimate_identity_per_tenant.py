# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28636: a savings_estimates row is identified per tenant and run number.

Drives the real ``SavingsProjectionRunner`` and the sync handler with two
tenants that send one run number, on an owned, migrated Postgres, and applies
the schema step's way back. INTEGRATION_POSTGRES_DSN names the owned container
the existing fixture starts, never a shared database.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import asyncpg
import pytest

from omnimarket.nodes.node_projection_savings.handlers.handler_projection_savings import (
    HandlerProjectionSavings,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_savings import (
    SavingsProjectionRunner,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from tests.test_omn18147_delegation_completed_using_rls import (
    local_postgres as local_postgres,
)
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    CANONICAL_TOPIC,
    DELEGATE_SKILL_TOPIC,
    FIRST,
    RUN,
    _canonical_payload,
    _delegate_skill_payload,
    _provisioned_runner,
)
from tests.test_omn21015_run_savings_real_postgres import (
    integration_postgres_dsn as integration_postgres_dsn,
)
from tests.test_omn21015_run_savings_real_postgres import postgres as postgres

_NODE_DIR = (
    Path(__file__).resolve().parents[2] / "src/omnimarket/nodes/node_projection_savings"
)
_STEP = "105_savings_estimates_identity_per_tenant.sql"
_TENANTS = (
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
)
_IDENTITY = ["session_id", "event_timestamp", "model_local", "model_cloud_baseline"]


def _sql(folder: str) -> str:
    return (_NODE_DIR / folder / _STEP).read_text("utf-8").replace("public.", "")


async def _identity_columns(conn: asyncpg.Connection) -> list[str]:
    rows = await conn.fetch(
        "SELECT a.attname FROM pg_index i "
        "CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, n) "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
        "WHERE i.indexrelid = to_regclass('ux_savings_estimates_identity') "
        "ORDER BY k.n"
    )
    return [row["attname"] for row in rows]


async def _project_both_tenants(
    runner: SavingsProjectionRunner, topic: str, payload: dict[str, object]
) -> None:
    for offset, tenant in enumerate(_TENANTS):
        meta = MessageMeta(partition=0, offset=offset, fallback_id=RUN, topic=topic)
        data = {**payload, "tenant_id": tenant}
        assert await runner.project_event(topic, data, meta)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        (DELEGATE_SKILL_TOPIC, _delegate_skill_payload(FIRST)),
        (CANONICAL_TOPIC, _canonical_payload(FIRST)),
    ],
    ids=["delegate_skill", "canonical"],
)
async def test_two_tenants_with_one_run_number_each_get_a_row(
    integration_postgres_dsn: str,
    topic: str,
    payload: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _provisioned_runner(integration_postgres_dsn) as (runner, conn):

        async def _own_tenant(data: dict[str, object]) -> str:
            return str(data["tenant_id"])

        monkeypatch.setattr(runner, "_resolve_row_tenant", _own_tenant)
        await _project_both_tenants(runner, topic, payload)
        await _project_both_tenants(runner, topic, payload)  # redelivery
        rows = await conn.fetch(
            "SELECT tenant_id FROM savings_estimates WHERE session_id = $1", RUN
        )

    assert sorted(row["tenant_id"] for row in rows) == sorted(_TENANTS)


@pytest.mark.integration
def test_sync_handler_keeps_one_row_per_tenant() -> None:
    db = InmemoryDatabaseAdapter()
    for number, tenant in enumerate(_TENANTS):
        db.upsert(
            "tenant_registry_mirror",
            "tenant_slug",
            {"tenant_slug": f"tenant-{number}", "tenant_uuid": tenant},
        )
    for tenant in (*_TENANTS, *_TENANTS):
        HandlerProjectionSavings().handle(
            {
                **_delegate_skill_payload(FIRST),
                "tenant_id": tenant,
                "_db": db,
                "_event_type": DELEGATE_SKILL_TOPIC,
            }
        )

    rows = db.query("savings_estimates", {"session_id": str(UUID(RUN))})
    assert sorted(str(row["tenant_id"]) for row in rows) == sorted(_TENANTS)


@pytest.mark.integration
async def test_schema_step_replays_and_has_a_way_back(
    integration_postgres_dsn: str,
) -> None:
    async with _provisioned_runner(integration_postgres_dsn) as (_, conn):
        await conn.execute(_sql("migrations"))
        assert await _identity_columns(conn) == [*_IDENTITY, "tenant_id"]

        insert = (
            "INSERT INTO savings_estimates (tenant_id, session_id, event_timestamp,"
            " model_local, model_cloud_baseline, local_cost_usd, cloud_cost_usd,"
            " savings_usd) VALUES ($1, 'run', now(), 'a', 'b', 0, 1, 1)"
        )
        async with conn.transaction():  # one now() for both rows
            for tenant in _TENANTS:
                await conn.execute(insert, tenant)

        # Two rows share an identity without the tenant: the way back refuses
        # and changes nothing.
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(_sql("rollback"))
        await conn.execute("ROLLBACK")
        assert await _identity_columns(conn) == [*_IDENTITY, "tenant_id"]

        await conn.execute(
            "DELETE FROM savings_estimates WHERE tenant_id = $1", _TENANTS[1]
        )
        await conn.execute(_sql("rollback"))
        assert await _identity_columns(conn) == _IDENTITY
        await conn.execute(_sql("migrations"))
        assert await _identity_columns(conn) == [*_IDENTITY, "tenant_id"]


@pytest.mark.integration
async def test_database_built_with_flat_migration_074_keeps_one_row_per_tenant(
    integration_postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flat migration 074 declares the identity as a named constraint.

    After the schema step, both customers' rows for one run number are stored.
    """
    async with _provisioned_runner(integration_postgres_dsn) as (runner, conn):
        await conn.execute(
            "ALTER TABLE savings_estimates ADD CONSTRAINT "
            "unique_savings_estimate_event UNIQUE (session_id, event_timestamp, "
            "model_local, model_cloud_baseline)"
        )
        await conn.execute(_sql("migrations"))

        async def _own_tenant(data: dict[str, object]) -> str:
            return str(data["tenant_id"])

        monkeypatch.setattr(runner, "_resolve_row_tenant", _own_tenant)
        await _project_both_tenants(
            runner, DELEGATE_SKILL_TOPIC, _delegate_skill_payload(FIRST)
        )
        rows = await conn.fetch(
            "SELECT tenant_id FROM savings_estimates WHERE session_id = $1", RUN
        )

    assert sorted(row["tenant_id"] for row in rows) == sorted(_TENANTS)
