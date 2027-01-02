# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27064: the savings view steps apply as one line and each keeps its rule.

Steps 105, 106 and 107 each replace the shared savings view, so a step written
from an older text would silently drop an earlier step's rule. After the whole
migration set is applied in order, this checks the rule each step adds:

- 106: an experiment run, and the estimate of one, change none of the three
  views;
- 107: a run on a model the manifest does not name is priced by the stored
  (backend, model) pair, else by a metered cost on the tenant overlay.
- every replaced view still reads as its invoker.
"""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest

from tests.test_omn17426_savings_aggregate_views_per_tenant import (
    _ENSURE_ROLES,
    OVERVIEW,
    SAVINGS,
)
from tests.test_omn27064_savings_publish_read_temp_bytes_real_postgres import (
    _MIGRATION_LOCK,
    _migrations,
    _prepared,
)

pytestmark = pytest.mark.integration

SERIES = "projection_delegation_savings_series"
TENANT = uuid.UUID("b3333333-3333-4333-8333-333333333333")

_EVENT = """
INSERT INTO delegation_events (
    correlation_id, session_id, tenant_id, task_type, delegated_to, model_name,
    cost_usd, cost_savings_usd, tokens_input, tokens_output, timestamp,
    created_at, cost_measurement_source, cost_tier_name, data_source
) VALUES ($1, $1, $2, 'research', 'backend-a', 'unlisted-model', $3, 0.5, 100, 50,
    TIMESTAMPTZ '2026-12-01', TIMESTAMPTZ '2026-12-01', $4, $5, $6)
"""

_ESTIMATE = """
INSERT INTO savings_estimates (
    event_timestamp, session_id, model_local, model_cloud_baseline,
    local_cost_usd, cloud_cost_usd, savings_usd, tenant_id, usage_source
) VALUES (TIMESTAMPTZ '2026-12-01', $1, 'unlisted-model', 'baseline', 1, 3, 2, $2,
    'measured')
"""


@pytest.fixture
async def line(
    postgres_fixture: asyncpg.Connection, request: pytest.FixtureRequest
) -> Any:
    #: The last step applied; unset applies the whole migration set.
    last: str | None = getattr(request, "param", None)
    conn = postgres_fixture
    schema = f"omn27064_line_{uuid.uuid4().hex[:12]}"
    await conn.execute(_MIGRATION_LOCK)
    await conn.execute(_ENSURE_ROLES)
    await conn.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    await conn.execute(f'SET search_path TO "{schema}", public')
    try:
        for migration in _migrations():
            if (
                last
                and migration.parent.parent.name == "node_projection_savings"
                and migration.name > last
            ):
                continue
            await conn.execute(_prepared(migration.read_text("utf-8")))
        yield conn
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


async def _event(
    conn: asyncpg.Connection,
    run: str,
    *,
    cost: float = 0.25,
    source: str = "metered",
    tier: str = "cheap_cloud",
    data_source: str = "real",
) -> None:
    await conn.execute(_EVENT, run, TENANT, cost, source, tier, data_source)


async def _served(conn: asyncpg.Connection, view: str) -> list[dict[str, Any]]:
    rows = await conn.fetch(f"SELECT * FROM {view} WHERE tenant_id = $1", str(TENANT))
    return [{k: v for k, v in dict(r).items() if k != "captured_at"} for r in rows]


# 107 restates the savings view, so 106 is also read on its own.
@pytest.mark.parametrize(
    "line",
    [None, "106_savings_views_exclude_experiment.sql"],
    ids=("whole-line", "up-to-106"),
    indirect=True,
)
@pytest.mark.parametrize("view", [SAVINGS, OVERVIEW, SERIES])
async def test_an_experiment_run_changes_no_savings_view(
    line: asyncpg.Connection, view: str
) -> None:
    await _event(line, "real-1")
    await line.execute(_ESTIMATE, "real-1", str(TENANT))
    before = await _served(line, view)
    assert before, f"positive control: {view} serves the real run"

    # One experiment run with an estimate, one without.
    await _event(line, "synthetic-1", data_source="experiment")
    await line.execute(_ESTIMATE, "synthetic-1", str(TENANT))
    await _event(line, "synthetic-2", data_source="experiment")
    # A later one in the real run's session, on another serving tier.
    await line.execute(
        "INSERT INTO delegation_events (correlation_id, session_id, tenant_id,"
        " cost_tier_name, data_source, timestamp, created_at) VALUES"
        " ('synthetic-3', 'real-1', $1, 'local', 'experiment',"
        " TIMESTAMPTZ '2026-12-01 01:00', TIMESTAMPTZ '2026-12-01 01:00')",
        TENANT,
    )

    assert await _served(line, view) == before


@pytest.mark.parametrize(
    ("pair_free", "cost", "source", "tier", "unpriced"),
    [
        # No pair and nothing else names a price.
        (None, 0.25, "metered", "cheap_cloud", 1),
        # No pair, a positive metered cost on the tenant overlay is a price.
        (None, 0.25, "metered", "tenant_overlay", 0),
        (None, 0.0, "metered", "tenant_overlay", 1),
        (None, 0.25, "manifest_compute", "tenant_overlay", 1),
        # A pair priced above zero prices a positive cost, not a stored zero.
        (False, 0.25, "manifest_compute", "cheap_cloud", 0),
        (False, 0.0, "metered", "cheap_cloud", 1),
        # A pair priced at zero is no price, even on the tenant overlay.
        (True, 0.25, "metered", "tenant_overlay", 1),
    ],
)
async def test_a_byok_run_is_priced_by_the_stored_pair(
    line: asyncpg.Connection,
    pair_free: bool | None,
    cost: float,
    source: str,
    tier: str,
    unpriced: int,
) -> None:
    if pair_free is not None:
        await line.execute(
            "INSERT INTO savings_priced_byok_pairs VALUES"
            " ('backend-a', 'unlisted-model', $1)",
            pair_free,
        )
    await _event(line, "run-1", cost=cost, source=source, tier=tier)

    [row] = await _served(line, SAVINGS)

    assert row["unpriced_call_count"] == unpriced


async def test_a_pair_of_another_backend_or_model_prices_nothing(
    line: asyncpg.Connection,
) -> None:
    await line.execute(
        "INSERT INTO savings_priced_byok_pairs VALUES"
        " ('backend-b', 'unlisted-model', FALSE),"
        " ('backend-a', 'other-model', FALSE)"
    )
    await _event(line, "run-1", source="manifest_compute")

    [row] = await _served(line, SAVINGS)

    assert (row["unpriced_call_count"], row["session_count"]) == (1, 1)


@pytest.mark.parametrize(
    "line",
    [
        None,
        "106_savings_views_exclude_experiment.sql",
        "105_savings_views_read_one_tenant.sql",
    ],
    ids=("whole-line", "up-to-106", "up-to-105"),
    indirect=True,
)
@pytest.mark.parametrize(
    "view",
    [
        SAVINGS,
        OVERVIEW,
        SERIES,
        "projection_delegation_quality_gate",
        "projection_delegation_model_routing",
        "projection_delegation_token_usage",
        "projection_delegation_daily",
    ],
)
async def test_every_replaced_view_still_reads_as_its_invoker(
    line: asyncpg.Connection, view: str
) -> None:
    """CREATE OR REPLACE VIEW drops the option, and without it the view reads
    with its owner's row-level-security policies."""
    options = await line.fetchval(
        "SELECT c.reloptions FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace "
        "WHERE c.relname = $1 AND n.nspname = current_schema()",
        view,
    )
    assert options is not None, f"{view} declares no reloptions at all"
    assert "security_invoker=true" in options, f"{view}: {options}"
