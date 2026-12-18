# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC7 on a real Postgres: migration 103's savings view prices a run on a free route.

Operator rulings 2026-12-17 ("yes free = $0", "yes local models also $0"), limited by Jonah on 2026-12-18:
only a route the routing settings declare free or local makes a cost of 0 or none, with tokens recorded, a
measured $0. Migration 103 writes that rule into public.projection_delegation_savings in SQL, and the shared
metering refresh applies it through priced_spend, so for one tenant the view's unpriced_call_count and the
refresh's runs_unknown_spend must be one figure.

The OMN-26444 store applies every savings and delegation migration, 103 included, but none of its runs records a
route, so it never reaches the rule. Each case here does, and carries the count worked out from the rule, since
both readings agreeing on 0 would pass equality alone.

Failure modes, each a case below:
  R1  a run on the local route or the cheap_frontier route with no stored cost or a stored 0 counts as unpriced
      in the view or in the refresh (the rule missing from either side, or the refresh not reading the route);
  R2  a ":free" model id on the customer's tenant_overlay route, or an unlisted model on a paid route, counts as
      priced (the rule wider than the routes the routing settings declare);
  R3  a recorded tier type is overridden by today's registry, either way;
  R4  a positive cost on a free route is taken as a price.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import asyncpg
import pytest

import tests.test_omn26444_shared_savings_unpriced_matches_refresh_real_postgres as omn26444
from tests.test_omn26444_shared_savings_unpriced_matches_refresh_real_postgres import (
    WHEN,
    _refresh,
    _view_count,
)

#: The OMN-26444 store: every savings and delegation migration, 103 included, in a disposable schema.
store = omn26444.store

# INTEGRATION_POSTGRES: real Postgres through conftest postgres_fixture.
pytestmark = pytest.mark.integration

FREE_ID = "vendor/neutral-model:free"
UNLISTED = "vendor/unlisted-model"

# case: (model, cost, cost_tier_name, cost_tier_type, tokens in, unpriced count expected)
CASES: dict[str, tuple[str, Decimal | None, str, str | None, int, int]] = {
    "local_route_no_cost": (UNLISTED, None, "local", None, 10, 0),
    "local_route_zero_cost": (UNLISTED, Decimal("0"), "local", None, 10, 0),
    "frontier_route_free_id_no_cost": (FREE_ID, None, "cheap_frontier", None, 10, 0),
    "free_id_on_tenant_overlay_zero_cost": (
        FREE_ID,
        Decimal("0"),
        "tenant_overlay",
        None,
        10,
        1,
    ),
    "free_id_on_tenant_overlay_no_cost": (FREE_ID, None, "tenant_overlay", None, 10, 1),
    "unlisted_on_paid_route": (UNLISTED, None, "cheap_cloud", None, 10, 1),
    "recorded_free_local_type": (UNLISTED, None, "cheap_cloud", "free_local", 10, 0),
    "recorded_metered_type_on_local": (UNLISTED, None, "local", "metered", 10, 1),
    "local_route_positive_cost": (UNLISTED, Decimal("0.01"), "local", None, 10, 1),
}


async def _route_run(conn: asyncpg.Connection, tenant: uuid.UUID, case: str) -> None:
    model, cost, tier, tier_type, tokens, _ = CASES[case]
    run = str(uuid.uuid4())
    await conn.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, data_source, cost_tier_name, cost_tier_type
        ) VALUES ($1, $1, $2, 'research', $3, $3, TRUE, $4::numeric, 0, $5, $5, $6, $6,
                  'no_cost_model', 'real', $7, $8)
        """,
        run,
        str(tenant),
        model,
        cost,
        tokens,
        WHEN,
        tier,
        tier_type or "",
    )


@pytest.mark.parametrize("case", list(CASES))
async def test_the_view_and_the_refresh_price_a_free_route_alike(
    case: str,
    store: asyncpg.Connection,
) -> None:
    tenant = uuid.uuid4()
    await _route_run(store, tenant, case)
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    expected = CASES[case][-1]
    assert (view, refresh) == (expected, expected), (case, view, refresh, expected)
