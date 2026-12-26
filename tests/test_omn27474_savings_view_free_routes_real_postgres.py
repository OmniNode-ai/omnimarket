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
  R2  a ":free" model id with no stored cost on the customer's tenant_overlay route, a paid model's stored zero
      there, or an unlisted model on a paid route, counts as priced (the rule wider than the routes the routing
      settings declare);
  R6  (AC38, operator ruling 2026-12-24) a ":free" model id with a stored cost of exactly 0 and tokens on the
      customer's tenant_overlay route counts as unpriced in the view or in the refresh, with or without the
      recorded tier type metered (the dev run of 2026-12-24);
  R3  a recorded tier type is overridden by today's registry, either way;
  R4  a positive cost on a free route is taken as a price;
  R5  (spec r5 AC15) a customer-key run that records its BYOK backend, on a model the provider catalogue or
      models.dev lists at $0, counts as priced in the refresh while the view, pricing only from the manifest,
      counts it unpriced -- one run, two readings. Since AC38 prices a ":free" id's stored zero itself,
      R5 runs on an id not named ":free" that the catalogue lists at $0.
  R7  (review 2026-12-25) a positive cost on a ":free" id, recorded with the metered source on the
      customer's key, is spend in the refresh while the view leaves it unpriced; or a model the pricing
      manifest prices above zero has its stored zero on the customer's route taken as $0 in either reading.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import asyncpg
import pytest

import tests.test_omn26444_shared_savings_unpriced_matches_refresh_real_postgres as omn26444
from omnimarket import pricing

WHEN = omn26444.WHEN
_refresh = omn26444._refresh
_view_count = omn26444._view_count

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
        0,
    ),
    "free_id_on_tenant_overlay_zero_cost_metered_type": (
        FREE_ID,
        Decimal("0"),
        "tenant_overlay",
        "metered",
        10,
        0,
    ),
    "unlisted_zero_on_tenant_overlay": (
        UNLISTED,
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


def _manifest_paid_model() -> str:
    """A model the real pricing manifest prices above zero; the store fills it into savings_priced_models."""
    table = pricing._load_table()
    return next(
        name
        for name, entry in sorted(table.models.items())
        if entry.input_cost_per_1k > 0 and entry.output_cost_per_1k > 0
    )


# R7 case: (model, or None for the manifest's paid model, cost, cost_tier_type, cost_measurement_source)
UNKNOWN_CASES: dict[str, tuple[str | None, Decimal, str | None, str]] = {
    "free_id_positive_metered_cost": (FREE_ID, Decimal("0.0042"), None, "metered"),
    "free_id_positive_metered_cost_metered_type": (
        FREE_ID,
        Decimal("0.0042"),
        "metered",
        "metered",
    ),
    "listed_paid_zero": (None, Decimal("0"), None, "no_cost_model"),
    "listed_paid_zero_metered_type": (None, Decimal("0"), "metered", "metered"),
}


@pytest.mark.parametrize("case", list(UNKNOWN_CASES))
async def test_a_free_ids_positive_cost_and_a_listed_paid_zero_stay_unpriced_in_both(
    case: str,
    store: asyncpg.Connection,
) -> None:
    model, cost, tier_type, source = UNKNOWN_CASES[case]
    model = model or _manifest_paid_model()
    tenant = uuid.uuid4()
    run = str(uuid.uuid4())
    await store.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, data_source, cost_tier_name, cost_tier_type
        ) VALUES ($1, $1, $2, 'research', $3, $3, TRUE, $4::numeric, 0, 10, 10, $5, $5,
                  $6, 'real', 'tenant_overlay', $7)
        """,
        run,
        str(tenant),
        model,
        cost,
        WHEN,
        source,
        tier_type or "",
    )
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    assert (view, refresh) == (1, 1), (case, view, refresh)


#: OMN-27474 spec r5 AC15: a neutral id not named ":free" on the OpenRouter BYOK backend; the test fixes its
#: catalogue price at $0. (AC38 prices a ":free" id's stored zero itself, before any catalogue read.)
BYOK_FREE_MODEL = "vendor/neutral-promo-model"
BYOK_BACKEND = "byok-openrouter"


@pytest.mark.integration
@pytest.mark.parametrize("cost", [Decimal("0"), None], ids=["zero_cost", "no_cost"])
async def test_a_catalogue_free_price_on_the_overlay_is_unpriced_in_both(
    cost: Decimal | None,
    store: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5: the view and the refresh both leave the run unpriced; the price call is fixed so the case always bites.

    The run names its BYOK backend in ``delegated_to`` as well as ``backend_id``: the metering refresh selects
    ``delegated_to`` and not ``backend_id``, and the catalogue is reached only through a backend it can resolve.
    """
    from omnimarket.handlers.routing import byok_provider_backends as catalogue

    asked: list[tuple[str, str]] = []

    def _price(backend_id: str, endpoint: str, model: str, **_: object) -> object:
        asked.append((backend_id, model))
        if model == BYOK_FREE_MODEL:
            return (
                (Decimal("0"), Decimal("0")),
                "models.dev",
                "2026-12-18T00:00:00+00:00",
            )
        return None

    monkeypatch.setattr(catalogue, "byok_model_price_with_source", _price)
    tenant = uuid.uuid4()
    run = str(uuid.uuid4())
    await store.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, data_source, cost_tier_name, cost_tier_type, backend_id
        ) VALUES ($1, $1, $2, 'research', $6, $3, TRUE, $4::numeric, 0, 281, 202, $5, $5,
                  'no_cost_model', 'real', 'tenant_overlay', '', $6)
        """,
        run,
        str(tenant),
        BYOK_FREE_MODEL,
        cost,
        WHEN,
        BYOK_BACKEND,
    )
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    assert (view, refresh) == (1, 1), (cost, view, refresh)
    if cost is not None:
        # Instrument: the refresh asked the catalogue, so its zero price is what the run was judged on.
        assert (BYOK_BACKEND, BYOK_FREE_MODEL) in asked
