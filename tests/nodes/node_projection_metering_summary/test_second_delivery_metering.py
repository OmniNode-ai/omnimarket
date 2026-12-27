# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28338: a metering refresh that fails part way stores none of a tenant's rows.

The writer runs the refresh command through ``handle`` against a real server,
and a trigger refuses the day rows, so the failure falls between the all row
(the point the next refresh continues from) and the days.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest
import yaml

from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)
from tests.test_omn19514_ticket_id_projection_real_postgres import _Postgres
from tests.test_omn19514_ticket_id_projection_real_postgres import postgres as postgres

pytestmark = pytest.mark.integration

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_metering_summary"
)
_TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
_T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
# The columns the refresh reads; node_projection_delegation owns the real table.
_DELEGATION_EVENTS = """
CREATE TABLE public.delegation_events (
    tenant_id UUID NOT NULL, correlation_id TEXT, created_at TIMESTAMPTZ,
    delegated_to TEXT, model_name TEXT, task_type TEXT,
    tokens_input INTEGER, tokens_output INTEGER,
    cost_usd NUMERIC, cost_savings_usd NUMERIC, data_source TEXT DEFAULT 'live',
    terminal_failure_cause TEXT, cost_tier_name TEXT,
    cost_measurement_source TEXT, cost_tier_type TEXT
);
"""
_REFUSE_DAYS = """
CREATE FUNCTION refuse_day_rows() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.window_kind = 'day' THEN RAISE EXCEPTION 'store stopped'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER refuse_day_rows BEFORE INSERT OR UPDATE ON public.metering_summary
    FOR EACH ROW EXECUTE FUNCTION refuse_day_rows();
"""


async def _admin(pg: _Postgres, database: str, sql: str, *params: Any) -> list[Any]:
    conn = await asyncpg.connect(**{**pg.connect_kwargs(), "database": database})
    try:
        if sql.lstrip().upper().startswith(("SELECT", "INSERT")):
            return list(await conn.fetch(sql, *params))
        await conn.execute(sql)
        return []
    finally:
        await conn.close()


@pytest.fixture
def database(postgres: _Postgres) -> Iterator[str]:
    name = f"omn28338_{uuid4().hex[:10]}"
    asyncio.run(_admin(postgres, postgres.database, f"CREATE DATABASE {name}"))
    try:
        for role in ("tenant_projection_writer", "omninode_runtime"):
            asyncio.run(
                _admin(
                    postgres,
                    name,
                    f"DO $$ BEGIN CREATE ROLE {role}; "
                    "EXCEPTION WHEN duplicate_object THEN NULL; END $$",
                )
            )
        asyncio.run(_admin(postgres, name, _DELEGATION_EVENTS))
        for migration in sorted((_NODE / "migrations").glob("*.sql")):
            asyncio.run(_admin(postgres, name, migration.read_text()))
        yield name
    finally:
        asyncio.run(
            _admin(
                postgres,
                postgres.database,
                f"DROP DATABASE IF EXISTS {name} WITH (FORCE)",
            )
        )


def _add_run(pg: _Postgres, database: str, at: datetime) -> None:
    asyncio.run(
        _admin(
            pg,
            database,
            "INSERT INTO public.delegation_events (tenant_id, correlation_id, "
            "created_at, delegated_to, model_name, task_type, tokens_input, "
            "tokens_output, cost_usd, cost_savings_usd) VALUES "
            "($1, $2, $3, 'fixture-model-a', 'fixture-model-a', 'document', 100, 50, 0.0001, 0.01)",
            _TENANT,
            str(uuid4()),
            at,
        )
    )


def _refresh(pg: _Postgres, database: str) -> None:
    writer = MeteringSummaryProjectionWriter()
    auth = quote_plus(pg.user)
    if pg.password:
        auth += ":" + quote_plus(pg.password)
    writer.bind_projection_database_url(
        f"postgresql://{auth}@{pg.host}:{pg.port}/{database}"
    )
    writer.handle(
        {
            "_topic": writer.store_refresh_topic,
            "refresh_id": str(uuid4()),
            "reason": "delegation_terminal",
            "requested_at": _T0.isoformat(),
            "tenant_ids": [_TENANT],
        }
    )


def _rebuild_view(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A day row's as_of is when that day was last folded, so a rebuild and an
    # incremental history differ there by design (OMN-21288); all else is equal.
    return [
        {k: v for k, v in r.items() if not (r["window_kind"] == "day" and k == "as_of")}
        for r in rows
    ]


def _stored(pg: _Postgres, database: str) -> list[dict[str, Any]]:
    rows = asyncio.run(
        _admin(
            pg,
            database,
            "SELECT * FROM public.metering_summary ORDER BY window_kind, window_start",
        )
    )
    return [
        {k: v for k, v in dict(r).items() if k != "projection_cursor"} for r in rows
    ]


@pytest.mark.parametrize("stored_first", [False, True])
def test_second_delivery_metering_after_a_failed_store(
    postgres: _Postgres, database: str, stored_first: bool
) -> None:
    _add_run(postgres, database, _T0)
    if stored_first:
        _refresh(postgres, database)
    before = _stored(postgres, database)
    _add_run(postgres, database, _T0 + timedelta(days=1))
    _add_run(postgres, database, _T0 + timedelta(days=2))

    asyncio.run(_admin(postgres, database, _REFUSE_DAYS))
    with pytest.raises(asyncpg.RaiseError, match="store stopped"):
        _refresh(postgres, database)
    assert _stored(postgres, database) == before

    asyncio.run(
        _admin(
            postgres,
            database,
            "DROP TRIGGER refuse_day_rows ON public.metering_summary",
        )
    )
    _refresh(postgres, database)
    redelivered = _stored(postgres, database)
    assert len(redelivered) == 4

    # A full rebuild of the same runs writes the same rows.
    asyncio.run(_admin(postgres, database, "TRUNCATE public.metering_summary"))
    _refresh(postgres, database)
    assert _rebuild_view(_stored(postgres, database)) == _rebuild_view(redelivered)


def test_second_delivery_metering_is_declared_idempotent() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    assert contract["descriptor"]["idempotent"] is True
