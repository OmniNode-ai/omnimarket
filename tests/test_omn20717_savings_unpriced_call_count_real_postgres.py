# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20717: the delegation savings aggregate counts unpriced calls.

Ruling (2026-10-14): a sum of ``delegation_events.cost_usd`` treats NULL as
unknown, not zero, and shows how many calls were unpriced next to the total.

``projection_delegation_savings`` already adds an unpriced call in as 0, which
leaves every total equal to the sum of the priced calls. What it could not do
was say so: a tenant whose calls were all unpriced read a local cost of 0.0
with nothing beside it. Migration 096 appends ``unpriced_call_count``. The
totals keep their values and stay numbers, because the pages read them as
numbers.

Each case seeds its own tenant, so one wrong count cannot hide behind another.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
import yaml

from omnimarket.handlers.savings_priced_models_fill import (
    refresh_shared_priced_models,
)
from tests.test_omn17426_savings_aggregate_views_per_tenant import (
    _ENSURE_ROLES,
    _NODES,
    _PUBLIC_SCHEMA,
    SAVINGS,
    _apply,
)

pytestmark = pytest.mark.integration

MIXED = uuid.UUID("11111111-1111-4111-8111-111111111111")
ALL_UNPRICED = uuid.UUID("22222222-2222-4222-8222-222222222222")
ALL_PRICED = uuid.UUID("33333333-3333-4333-8333-333333333333")
ESTIMATED = uuid.UUID("44444444-4444-4444-8444-444444444444")
MANIFEST_CHECK = uuid.UUID("55555555-5555-4555-8555-555555555555")
WHEN = datetime(2026, 10, 15, 12, tzinfo=UTC)

PRICED_MODEL = "gpt-4o"
UNLISTED_MODEL = "not-in-the-pricing-manifest"

#: The columns the view served before 096, in order. 096 may only append.
EXISTING_COLUMNS = [
    "cumulative_savings_usd",
    "cumulative_local_cost_usd",
    "cumulative_cloud_cost_usd",
    "baseline_model",
    "pricing_manifest_version",
    "session_count",
    "sessions",
    "captured_at",
    "provisioned",
    "latest_projection_updated_at",
    "cumulative_counterfactual_baseline_usd",
    "tenant_id",
]


async def _call(
    conn: asyncpg.Connection,
    run: str,
    tenant: uuid.UUID,
    cost: Decimal | None,
    source: str,
    saving: Decimal = Decimal(0),
    *,
    model: str = "qwen",
    tier_type: str = "",
) -> None:
    await conn.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, cost_tier_type
        ) VALUES ($1, $1, $2, 'research', 'local', $7, TRUE, $3::numeric,
                  $4, 10, 10, $5, $5, $6, $8)
        """,
        run,
        tenant,
        cost,
        saving,
        WHEN,
        source,
        model,
        tier_type,
    )


class _FillAdapter:
    """Strip ``public.`` so the fill runs in the test schema."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in await self._conn.fetch(_PUBLIC_SCHEMA.sub("", query), *params)
        ]


@pytest.fixture
async def views(postgres_fixture: asyncpg.Connection) -> Any:
    conn = postgres_fixture
    schema = f"omn20717s_{uuid.uuid4().hex[:12]}"
    await conn.execute(_ENSURE_ROLES)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    await conn.execute(f'SET search_path TO "{schema}", public')
    try:
        await _apply(conn)
        await refresh_shared_priced_models(_FillAdapter(conn))
        await _call(
            conn,
            "mixed-priced",
            MIXED,
            Decimal("0.25"),
            "metered",
            Decimal("0.5"),
            model=PRICED_MODEL,
        )
        await _call(
            conn, "mixed-unpriced", MIXED, None, "no_cost_model", model=PRICED_MODEL
        )
        await _call(conn, "unpriced-only", ALL_UNPRICED, None, "no_cost_model")
        await _call(
            conn,
            "priced-only",
            ALL_PRICED,
            Decimal("0.1"),
            "metered",
            model=PRICED_MODEL,
        )
        await _call(
            conn,
            "free-local",
            ALL_PRICED,
            Decimal(0),
            "free_local",
            model=PRICED_MODEL,
            tier_type="free_local",
        )
        # An unpriced call that a savings estimate also prices: the estimate's cost is
        # the one the view serves, but the call has no named price, so the shared
        # refresh counts it unknown spend and the view counts it too (OMN-26444).
        await _call(conn, "estimated", ESTIMATED, None, "no_cost_model")
        # OMN-26444 ruling (c): a priced call beside an unlisted-model call;
        # only the unlisted call counts as unpriced.
        await _call(
            conn,
            "manifest-priced",
            MANIFEST_CHECK,
            Decimal("0.1"),
            "metered",
            model=PRICED_MODEL,
        )
        await _call(
            conn,
            "manifest-unlisted",
            MANIFEST_CHECK,
            Decimal("0.1"),
            "metered",
            model=UNLISTED_MODEL,
        )
        await conn.execute(
            """
            INSERT INTO savings_estimates (
                event_timestamp, session_id, model_local, model_cloud_baseline,
                local_cost_usd, cloud_cost_usd, savings_usd, tenant_id,
                task_type, prompt_tokens, completion_tokens, usage_source
            ) VALUES ($1, 'estimated', 'qwen', 'baseline', 0.03, 0.09, 0.06,
                      $2, 'research', 10, 10, 'measured')
            """,
            WHEN,
            str(ESTIMATED),
        )
        yield conn
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


async def _row(conn: asyncpg.Connection, tenant: uuid.UUID) -> Any:
    row = await conn.fetchrow(
        f"SELECT * FROM {SAVINGS} WHERE tenant_id = $1", str(tenant)
    )
    assert row is not None, f"positive control: tenant {tenant} has a row"
    return row


async def test_a_mixed_tenant_counts_the_unpriced_call_and_keeps_its_totals(
    views: asyncpg.Connection,
) -> None:
    row = await _row(views, MIXED)
    # The NULL-cost call is unpriced (cost_usd IS NULL); the 0.25 run on a
    # manifest-listed model is priced.
    assert row["unpriced_call_count"] == 1
    assert row["session_count"] == 2
    assert row["cumulative_local_cost_usd"] == pytest.approx(0.25)
    assert row["cumulative_cloud_cost_usd"] == pytest.approx(0.75)
    assert row["cumulative_savings_usd"] == pytest.approx(0.5)


async def test_a_tenant_with_nothing_priced_says_so_beside_its_zero(
    views: asyncpg.Connection,
) -> None:
    row = await _row(views, ALL_UNPRICED)
    assert row["unpriced_call_count"] == 1
    # Still a number: the pages read it as one. The count is what says the
    # zero is not a measured zero.
    assert row["cumulative_local_cost_usd"] == 0.0


async def test_priced_calls_and_a_measured_free_call_count_none(
    views: asyncpg.Connection,
) -> None:
    row = await _row(views, ALL_PRICED)
    # Both runs use a manifest-listed model: the 0.1 cost is a named price, and
    # the 0.0 call ran on a free_local route, which prices a zero at $0
    # (OMN-27474 AC2). Off a free route the same zero on a priced model is
    # unpriced (OMN-27474 F30, operator ruling 2026-12-25), so the route is
    # recorded here.
    assert row["unpriced_call_count"] == 0
    assert row["cumulative_local_cost_usd"] == pytest.approx(0.1)


async def test_a_call_a_savings_estimate_prices_is_still_counted_unpriced(
    views: asyncpg.Connection,
) -> None:
    row = await _row(views, ESTIMATED)
    assert row["cumulative_local_cost_usd"] == pytest.approx(0.03)
    # OMN-26444 (migration 102): the count follows the shared refresh's rule, which
    # has no carve-out for a run that has a saving; 101 excluded it and counted 0.
    assert row["unpriced_call_count"] == 1


async def test_the_count_is_appended_and_the_view_still_reads_as_its_invoker(
    views: asyncpg.Connection,
) -> None:
    schema = await views.fetchval("SELECT current_schema()")
    columns = [
        r["column_name"]
        for r in await views.fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
            schema,
            SAVINGS,
        )
    ]
    assert columns == [
        *EXISTING_COLUMNS,
        "unpriced_call_count",
        "measured_run_count",
        "estimated_run_count",
        "unknown_run_count",
    ]
    options = await views.fetchval(
        "SELECT c.reloptions FROM pg_class c JOIN pg_namespace n"
        " ON n.oid = c.relnamespace WHERE n.nspname = $1 AND c.relname = $2",
        schema,
        SAVINGS,
    )
    assert "security_invoker=true" in (options or [])


def test_the_savings_exposure_serves_the_count() -> None:
    contract = yaml.safe_load(
        (_NODES / "node_projection_savings/contract.yaml").read_text("utf-8")
    )

    def exposures(value: Any) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if isinstance(value, dict):
            if value.get("table") == SAVINGS and "columns" in value:
                found.append(value)
            for item in value.values():
                found.extend(exposures(item))
        elif isinstance(value, list):
            for item in value:
                found.extend(exposures(item))
        return found

    served = exposures(contract)
    assert served, "positive control: the savings exposure is declared"
    for exposure in served:
        assert "unpriced_call_count" in exposure["columns"]


async def test_a_model_missing_from_the_pricing_manifest_counts_as_unpriced(
    views: asyncpg.Connection,
) -> None:
    """OMN-26444 ruling (c): a model the pricing manifest does not list counts as
    unpriced even when its stored cost is not NULL."""
    row = await _row(views, MANIFEST_CHECK)
    assert row["unpriced_call_count"] == 1
    assert row["session_count"] == 2
