# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real-Postgres proof that the lazily loaded run models still write the eval run rows (OMN-26336).

The writer used to import the run models and build its run handler at construction. Both now load with the first run
event, so this runs a run-completed event through the writer's own SQL against the real delegation eval tables, inside a
transaction that is rolled back, and reads the rows back. A redelivery adds no row.

The integration_postgres_dsn fixture reads the INTEGRATION_POSTGRES host, port, user and database settings from
tests/conftest.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.models.model_projection_derived_write import (
    ModelProjectionDerivedWrite,
)
from omnimarket.nodes.node_projection_delegation_eval.handlers.handler_delegation_eval_writer import (
    DelegationEvalProjectionWriter,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_golden_chain_projection_delegation_eval import (
    _TENANT,
    _gate_items,
    _run_payload,
)

_MIGRATIONS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_delegation_eval"
    / "migrations"
)
_TABLES = (
    "0003_create_delegation_eval_item_verdicts.sql",
    "0004_create_delegation_eval_results.sql",
    "0007_add_generation_stability_to_delegation_eval_results.sql",
    "0008_harness_eval_identity.sql",
)


class _ConnectionDb(AsyncpgAdapter):
    """The writer's db seam over one open connection, so the rows stay inside the rolled-back transaction."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        super().__init__(dsn="unused-the-connection-is-already-open")
        self._conn = conn

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(
        self,
        query: str,
        *params: Any,
        tenant: str | None = None,
        derived_write: ModelProjectionDerivedWrite | None = None,
    ) -> list[dict[str, Any]]:
        return [dict(row) for row in await self._conn.fetch(query, *params)]


@pytest.mark.integration
async def test_run_completed_event_writes_rows_once(
    integration_postgres_dsn: str,
) -> None:
    conn = await asyncpg.connect(integration_postgres_dsn)
    transaction = conn.transaction()
    await transaction.start()
    try:
        for name in _TABLES:
            await conn.execute((_MIGRATIONS / name).read_text(encoding="utf-8"))
        writer = DelegationEvalProjectionWriter()
        writer._db = _ConnectionDb(conn)
        payload = _run_payload(_gate_items())
        meta = MessageMeta(partition=0, offset=0, fallback_id="omn26336")
        first = await writer._project_run(payload, meta)
        verdicts = await conn.fetchval(
            "SELECT count(*) FROM public.delegation_eval_item_verdicts "
            "WHERE tenant_id = $1 AND eval_run_id = $2",
            UUID(_TENANT),
            UUID(payload["eval_run_id"]),
        )
        results = await conn.fetchval(
            "SELECT count(*) FROM public.delegation_eval_results "
            "WHERE tenant_id = $1 AND eval_run_id = $2",
            UUID(_TENANT),
            UUID(payload["eval_run_id"]),
        )
        assert verdicts == 5
        assert first["rows_upserted"] == verdicts + results
        again = await writer._project_run(payload, meta)
        assert again["rows_upserted"] == 0
    finally:
        await transaction.rollback()
        await conn.close()
