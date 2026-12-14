# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the plan store from the tenant provision node's identity database overlay."""

from __future__ import annotations

from omnimarket.nodes.node_tenant_plan_assign_effect.handlers.tenant_plan_postgres import (
    TenantPlanPostgres,
    TenantPlanStoreUnavailableError,
)
from omnimarket.nodes.node_tenant_provision_effect.overlay import (
    ModelTenantProvisionOverlay,
    load_overlay,
)


def build_store(overlay: ModelTenantProvisionOverlay) -> TenantPlanPostgres:
    database = overlay.database

    async def dsn() -> str:
        from omnimarket.inference.secret_store_resolver import (
            secret_store_from_config_path,
        )

        store = secret_store_from_config_path(database.secret_resolver_config_path)
        value = await store.get_secret(database.dsn_secret)
        if not value:
            raise TenantPlanStoreUnavailableError("database secret has no value")
        return str(value)

    return TenantPlanPostgres(
        dsn_resolver=dsn,
        max_pool_size=database.max_pool_size,
        query_timeout_seconds=database.query_timeout_seconds,
    )


__all__ = ["build_store", "load_overlay"]
