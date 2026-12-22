# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23175: a canonical terminal with synthetic provenance stores data_source experiment on real Postgres.

Same setup as the OMN-24874 real-Postgres test: the full migration chain, the connection from the INTEGRATION_POSTGRES_*
variables through the OMN-15909 gate's ``_base_dsn``, and a skip when none is reachable. The label comes from
``canonical_terminal_data_source`` in ``model_terminal_precedence``, so the stored column proves that helper end to end.
"""

from __future__ import annotations

import pytest

from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import PROJECTION_TENANT_SLUG, PROJECTION_TENANT_UUID
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _MIGRATIONS_DIR,
    _provisioned_runner,
)
from tests.test_omn23175_canonical_terminal_labels_synthetic_run import (
    ORGANIC,
    SYNTHETIC,
    canonical_completed,
)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provenance", "expected"),
    [(SYNTHETIC, "experiment"), (None, "real"), (ORGANIC, "real")],
    ids=["synthetic", "none", "organic"],
)
async def test_canonical_terminal_stores_its_own_label(
    provenance: dict[str, str] | None, expected: str
) -> None:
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
        payload = canonical_completed(provenance)
        payload["tenant_id"] = str(PROJECTION_TENANT_UUID)
        cid = payload["correlation_id"]
        assert await runner.project_event(
            runner._topic_delegation_completed,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        assert (
            await conn.fetchval(
                "SELECT data_source FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            == expected
        )
