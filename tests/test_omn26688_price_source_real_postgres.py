# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC3: the shared store never gets the local store's price source, on real Postgres.

The local file keeps where a run's cost came from in two columns that no migration adds. A
writer that named one of them to Postgres, or asked for one to work out the saving, would
fail every write there with an undefined column. A double of the store cannot show that.

Uses the full migration chain; the connection comes from the INTEGRATION_POSTGRES_*
variables, and the test skips when none is reachable.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from omnimarket.enums.enum_cost_source import EnumCostSource
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_price_source import (
    HandlerRunPriceSource,
)
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from tests.helpers.tenant_registry import PROJECTION_TENANT_SLUG, PROJECTION_TENANT_UUID
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _MIGRATIONS_DIR,
    _base_dsn,
    _provisioned_runner,
)
from tests.unit.projection.test_delegation_data_source_experiment_omn19448 import (
    recorded_terminal,
)

_COST = 0.0000132


def _call(backend: str, tier: str, cost: str, source: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        model_id="a-model",
        backend=backend,
        tier=tier,
        result=SimpleNamespace(
            actual_cost_usd=cost,
            cost_source=EnumCostSource.ESTIMATED,
            price_source=source,
            price_read_at=None,
            tokens_in=11,
            tokens_out=22,
        ),
    )


# A local try, which is free, and then the paid call on a saved key.
_CALLS = (
    _call("a-model", "local", "0", None),
    _call("byok-zai", "cheap_cloud", str(_COST), "models.dev"),
)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "price",
    [
        {"price_source": "models.dev", "price_read_at": "2026-12-28T06:00:00Z"},
        # Every terminal from the bus: the local store clears its two columns then.
        None,
        # The local dispatch: worked out from the run's calls.
        "worked out",
    ],
)
async def test_a_run_is_stored_without_a_price_source(
    price: dict[str, object] | str | None,
) -> None:
    async with _provisioned_runner() as (_runner, conn, schema):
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
        payload = recorded_terminal()
        payload["tenant_id"] = str(PROJECTION_TENANT_UUID)
        payload["metrics"] = {
            **payload["metrics"],
            "cost_usd": _COST,
            "cost_measured": True,
        }
        terminal = ModelDelegateSkillTerminalProjection.from_payload(payload)
        if isinstance(price, str):
            price = HandlerRunPriceSource().columns(_CALLS, terminal)
            assert price["price_source"] == "models.dev"
        written = await asyncio.to_thread(
            HandlerProjectionDelegation().project_delegate_skill_terminal,
            terminal,
            PostgresSyncProjectionAdapter(_base_dsn(), schema=schema),
            price=price,
        )
        assert written.rows_upserted == 1
        row = await conn.fetchrow(
            "SELECT * FROM delegation_events WHERE correlation_id = $1",
            payload["correlation_id"],
        )
        assert float(row["cost_usd"]) == _COST
        assert not {"price_source", "price_read_at"} & set(row.keys())
