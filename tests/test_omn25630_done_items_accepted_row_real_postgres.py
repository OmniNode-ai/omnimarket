# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25630: the done-items writer binds an accepted-row payload against a real Postgres table.

A database double accepts a bound parameter of any Python type, so only a real connection proves the
rows an accepted-row message makes (live and bootstrap) bind and land in the migration's table.
It SKIPS without a reachable database and provisions a throwaway schema. Signal: ``INTEGRATION_POSTGRES``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.models.model_work_ledger_accepted_row import (
    EnumAcceptedRowSource,
    ModelAcceptedRowEvent,
)
from omnimarket.nodes.node_projection_done_items.handlers.handler_done_items_writer import (
    COLUMNS,
    done_items_from_payload,
    upsert_statement,
)

pytestmark = pytest.mark.integration

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_done_items/migrations"
    / "0000_create_done_items.sql"
)
DONE = "2026-11-17T10:00:00Z | TERMINAL | lane=alpha | ticket=OMN-1 | outcome=done | running_path=onex x | finished"


def _dsn() -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"


async def _connect_or_skip() -> asyncpg.Connection:
    if not os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    ):
        pytest.skip("no Postgres password set -- skipping the OMN-25630 write path")
    try:
        return await asyncpg.connect(_dsn())
    except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - infra
        pytest.skip(f"no reachable Postgres for the OMN-25630 write path: {exc}")
    raise AssertionError("unreachable")


@pytest.mark.integration
@pytest.mark.parametrize("source", ["live", "bootstrap"])
async def test_accepted_row_payload_lands_in_the_done_items_table(source: str) -> None:
    conn = await _connect_or_skip()
    schema = f"omn25630_{uuid4().hex[:12]}"
    try:
        await conn.execute(f"CREATE SCHEMA {schema}")
        ddl = MIGRATION.read_text().replace("omninode_internal", schema)
        await conn.execute(ddl)
        event = ModelAcceptedRowEvent(
            ledger_id="rolling-work-ledger",
            row_id=work_ledger_row_id(DONE),
            raw_row=DONE,
            source=EnumAcceptedRowSource(source),
            ledger_seq=1 if source == "live" else None,
            legacy_ordinal=None if source == "live" else 1,
        )
        items = done_items_from_payload(event.model_dump(mode="json"))
        assert [item.ticket for item in items] == ["OMN-1"]
        item = items[0]
        values = {
            "ticket": item.ticket,
            "done_at": item.done_at,
            "done_row_id": item.done_row_id,
            "lane": item.lane,
            "pr": item.pr,
            "closes": item.closes,
            "projected_at": datetime.now(UTC),
        }
        returned = await conn.fetch(
            upsert_statement(f"{schema}.done_items"), *(values[c] for c in COLUMNS)
        )
        assert [r["ticket"] for r in returned] == ["OMN-1"]
        stored = await conn.fetchrow(
            f"SELECT done_row_id FROM {schema}.done_items WHERE ticket = 'OMN-1'"
        )
        assert stored is not None
        assert stored["done_row_id"] == work_ledger_row_id(DONE)
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await conn.close()
