# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26444: AC1 — on a real Postgres, for each tenant, the shared savings view
public.projection_delegation_savings column unpriced_call_count must equal
runs_unknown_spend from the shared metering refresh over the same
delegation_events rows."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import asyncpg
import pytest

from omnimarket.handlers import model_catalog
from omnimarket.handlers.model_catalog import ModelsDevIndex
from omnimarket.handlers.routing.byok_provider_backends import load_byok_plan_catalog
from omnimarket.handlers.savings_priced_models_fill import (
    refresh_shared_priced_models,
)
from omnimarket.models.model_local_install_schema import local_priced_models_rows
from omnimarket.models.model_metering_summary_refresh_requested import (
    EnumMeteringRefreshReason,
    ModelMeteringSummaryRefreshRequested,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_projection_metering_summary import (
    ModelMeteringSummaryFoldRequest,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)
from omnimarket.nodes.node_projection_metering_summary.metering_incremental_refresh import (
    refresh_incrementally,
)
from omnimarket.nodes.node_projection_metering_summary.metering_refresh_coalescer import (
    MeteringRefreshCoalescer,
)
from omnimarket.nodes.node_projection_metering_summary.models import (
    ModelMeteringRecord,
)
from omnimarket.pricing import _load_table
from tests.test_omn17426_savings_aggregate_views_per_tenant import (
    _CONCURRENT_INDEX,
    _ENSURE_ROLES,
    _MIGRATION_NODES,
    _NODES,
    _PUBLIC_SCHEMA,
    SAVINGS,
)

# INTEGRATION_POSTGRES: real Postgres through conftest postgres_fixture.
pytestmark = pytest.mark.integration

WHEN = datetime(2026, 10, 15, 12, tzinfo=UTC)

PRICED = "gpt-4o"
FREE = "qwen3.6-35b-a3b"
FREE_UPPER = "Qwen3.6-35B-A3B"
UNLISTED = "definitely-unlisted-model"

_REASON = next(iter(EnumMeteringRefreshReason))
#: The metering refresh reads public.metering_summary, so its node is migrated too.
_NODES_MIGRATED = (*_MIGRATION_NODES, "node_projection_metering_summary")


def _run(
    conn,
    run,
    tenant,
    *,
    model,
    cost,
    tokens_in=10,
    tokens_out=10,
    data_source="real",
    cause=None,
    delegated_to=None,
    model_name=None,
):
    return conn.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, data_source, terminal_failure_cause
        ) VALUES ($1, $1, $2, 'research', $3, $10, TRUE, $4::numeric, 0, $5, $6, $7, $7, 'metered', $8, $9)
        """,
        str(run),
        str(tenant),
        model if delegated_to is None else delegated_to,
        cost,
        tokens_in,
        tokens_out,
        WHEN,
        data_source,
        cause,
        model if model_name is None else model_name,
    )


# The tenant cases cover the refresh predicate inputs against one run per tenant. The
# NULL-cost cases also expose the old view's stored-NULL rule, which counted rows the
# shared refresh excludes.
CASES: dict[str, tuple[uuid.UUID, list[dict]]] = {
    "null_cost_listed": (uuid.uuid4(), [{"model": PRICED, "cost": None}]),
    "unlisted_zero": (uuid.uuid4(), [{"model": UNLISTED, "cost": Decimal("0")}]),
    "free_positive": (uuid.uuid4(), [{"model": FREE, "cost": Decimal("0.01")}]),
    "upper_case_free_zero": (
        uuid.uuid4(),
        [{"model": FREE_UPPER, "cost": Decimal("0")}],
    ),
    "priced_positive": (uuid.uuid4(), [{"model": PRICED, "cost": Decimal("0.02")}]),
    "no_tokens": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "tokens_in": 0, "tokens_out": 0}],
    ),
    "input_only_tokens": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "tokens_in": 10, "tokens_out": 0}],
    ),
    "output_only_tokens": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "tokens_in": 0, "tokens_out": 10}],
    ),
    "empty_model_name_falls_back_to_delegated_to": (
        uuid.uuid4(),
        [
            {
                "model": PRICED,
                "model_name": "",
                "delegated_to": PRICED,
                "cost": Decimal("0.02"),
            }
        ],
    ),
    "returned_to_caller": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "cause": "returned_to_caller"}],
    ),
    "other_terminal_failure": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "cause": "timeout"}],
    ),
    "fixture": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "data_source": "fixture"}],
    ),
    "experiment": (
        uuid.uuid4(),
        [{"model": UNLISTED, "cost": None, "data_source": "experiment"}],
    ),
    # No NULL data_source case: delegation_events.data_source is NOT NULL DEFAULT 'real'
    # (node_projection_delegation 0049, 0064), so the shared lanes never hold one.
    "mixed": (
        uuid.uuid4(),
        [
            {"model": PRICED, "cost": Decimal("0.02")},
            {"model": UNLISTED, "cost": Decimal("0")},
            {"model": PRICED, "cost": None},
        ],
    ),
}
# The unpriced count each case must reach, worked out from the rule (review of
# omnimarket#6629, 2026-12-13): the view and the refresh agreeing is not enough,
# since both reading 0 for a case that should count would pass equality alone.
EXPECTED_UNPRICED: dict[str, int] = {
    "null_cost_listed": 1,
    "unlisted_zero": 1,
    "free_positive": 1,
    "upper_case_free_zero": 0,
    "priced_positive": 0,
    "no_tokens": 0,
    "input_only_tokens": 1,
    "output_only_tokens": 1,
    "empty_model_name_falls_back_to_delegated_to": 0,
    "returned_to_caller": 0,
    "other_terminal_failure": 1,
    "fixture": 0,
    "experiment": 0,
    "mixed": 2,
}
OTHER_TENANT = uuid.uuid4()
OTHER_RUNS = [
    {"model": UNLISTED, "cost": Decimal("0")},
    {"model": UNLISTED, "cost": Decimal("0")},
]


@pytest.fixture
async def store(postgres_fixture):
    conn = postgres_fixture
    schema = f"omn26444_{uuid.uuid4().hex[:12]}"
    await conn.execute(_ENSURE_ROLES)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    await conn.execute(f'SET search_path TO "{schema}", public')
    for node in _NODES_MIGRATED:
        for path in sorted(
            (_NODES / node / "migrations").glob("*.sql"), key=lambda p: p.name
        ):
            name = path.name
            sql = path.read_text()
            sql = _CONCURRENT_INDEX.sub("CREATE INDEX", sql)
            sql = _PUBLIC_SCHEMA.sub("", sql)
            try:
                await conn.execute(sql)
            except Exception as exc:
                raise AssertionError(f"migration {name} failed: {exc}") from exc
    for tenant, runs in CASES.values():
        for kwargs in runs:
            await _run(conn, uuid.uuid4(), tenant, **kwargs)
    for kwargs in OTHER_RUNS:
        await _run(conn, uuid.uuid4(), OTHER_TENANT, **kwargs)
    # The writer's own fill, through the same adapter surface the refresh reads use.
    await refresh_shared_priced_models(_Reads(conn))
    try:
        yield conn
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


class _Reads:
    def __init__(self, conn):
        self._conn = conn

    async def execute_in_transaction(
        self, queries: list[tuple[str, tuple[Any, ...]]], *, tenant: str | None = None
    ) -> None:
        for query, params in queries:
            await self.execute(query, *params, tenant=tenant)

    async def execute(self, query, *params, tenant=None):
        # The refresh names public.<table>; this test builds them in its own schema.
        return [
            dict(r)
            for r in await self._conn.fetch(_PUBLIC_SCHEMA.sub("", query), *params)
        ]


async def _refresh(tenant: uuid.UUID, conn) -> int:
    captured: list = []

    async def store_rows(rows):
        rows = list(rows)
        captured.extend(rows)
        return len(rows)

    async def run_blocking(fn, *args):
        return fn(*args)

    req = ModelMeteringSummaryRefreshRequested(
        refresh_id=str(uuid.uuid4()),
        reason=_REASON,
        tenant_ids=(str(tenant),),
        days=None,
        requested_at=WHEN,
    )
    result = await refresh_incrementally(
        req,
        reads_for=lambda _name: _Reads(conn),
        store_rows=store_rows,
        run_blocking=run_blocking,
        full_rebuild_reasons=(_REASON,),
        chunk_records=1000,
    )
    if not captured:
        # A tenant whose every run the refresh leaves out (fixture, experiment) is
        # reported without runs and never folded: its unknown spend is zero.
        assert result["tenants_without_runs"] == [str(tenant)], result
        return 0
    all_rows = [row for row in captured if row.window_kind == "all"]
    assert len(all_rows) == 1, all_rows
    return all_rows[0].runs_unknown_spend


async def _view_count(conn, tenant: uuid.UUID) -> int:
    row = await conn.fetchrow(
        f"SELECT unpriced_call_count FROM {SAVINGS} WHERE tenant_id = $1",
        str(tenant),
    )
    assert row is not None, f"no view row for tenant {tenant}"
    return int(row["unpriced_call_count"])


@pytest.mark.parametrize("case", list(CASES))
async def test_view_unpriced_equals_refresh_unknown_spend(case, store):
    tenant, _ = CASES[case]
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    assert view == refresh, f"case={case} view={view} refresh={refresh}"
    assert view == EXPECTED_UNPRICED[case], (
        f"case={case} view={view} expected={EXPECTED_UNPRICED[case]}"
    )


def test_every_case_has_an_expected_count() -> None:
    assert set(EXPECTED_UNPRICED) == set(CASES)


async def test_other_tenant_not_counted(store):
    other_view = await _view_count(store, OTHER_TENANT)
    other_refresh = await _refresh(OTHER_TENANT, store)
    assert other_view == other_refresh == 2, (
        f"OTHER view={other_view} refresh={other_refresh}"
    )
    mixed_tenant, _ = CASES["mixed"]
    mixed_view = await _view_count(store, mixed_tenant)
    mixed_refresh = await _refresh(mixed_tenant, store)
    assert mixed_view == mixed_refresh, (
        f"mixed view={mixed_view} refresh={mixed_refresh}; OTHER's runs leaked into mixed"
    )


async def test_view_has_no_per_row_anti_join(store):
    rows = await store.fetch("EXPLAIN (FORMAT TEXT) SELECT * FROM " + SAVINGS)
    plan = "\n".join(r["QUERY PLAN"] for r in rows)
    assert "Nested Loop Anti Join" not in plan, "view uses a per-row anti join"


async def test_the_fill_runs_under_the_writer_role(store) -> None:
    """Review finding 1 (OMN-26444): the metering writer fills savings_priced_models as tenant_projection_writer, not as a superuser, so the role migration 102 grants must be enough for the one-statement upsert-and-delete; without UPDATE the ON CONFLICT DO UPDATE is refused with permission denied."""
    schema = await store.fetchval("SELECT current_schema()")
    await store.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO tenant_projection_writer')
    await store.execute("SET ROLE tenant_projection_writer")
    try:
        filled = await refresh_shared_priced_models(_Reads(store))
        count = await store.fetchval("SELECT count(*) FROM savings_priced_models")
    finally:
        await store.execute("RESET ROLE")
    assert filled > 0, "positive control: the manifest names at least one model"
    assert count == filled


async def test_unpriced_run_with_a_priced_saving_counts_in_both(store) -> None:
    """Independent review of omnimarket#6629 (OMN-26444), defect 2: a run whose model has no named price but whose session has a priced savings_estimates row. The view and the refresh must both count it (the view no longer excludes a run that has a saving)."""
    tenant = uuid.uuid4()
    run = uuid.uuid4()
    await _run(store, run, tenant, model=UNLISTED, cost=Decimal("0"))
    await store.execute(
        """
        INSERT INTO savings_estimates (
            event_timestamp, session_id, model_local, model_cloud_baseline,
            local_cost_usd, cloud_cost_usd, savings_usd, tenant_id,
            task_type, prompt_tokens, completion_tokens, usage_source
        ) VALUES ($1, $2, $3, 'claude-opus-4.1', 0.01, 0.05, 0.04, $4,
                  'research', 10, 10, 'measured')
        """,
        WHEN,
        str(run),
        UNLISTED,
        str(tenant),
    )
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    assert view == refresh, f"view={view} refresh={refresh}"


#: A model the manifest never names, so only a fill can remove it.
_SENTINEL = "omn26444-sentinel-not-in-manifest"


async def _seed_sentinel(store) -> list[tuple[str, bool]]:
    """Start from one row the manifest does not name, so a fill is visible either way."""
    await store.execute("TRUNCATE savings_priced_models")
    await store.execute(
        "INSERT INTO savings_priced_models (model_key, free) VALUES ($1, FALSE)",
        _SENTINEL,
    )
    return await _priced_models(store)


async def _priced_models(store) -> list[tuple[str, bool]]:
    # Sorted here, not by ORDER BY, so the database collation cannot reorder it.
    rows = await store.fetch("SELECT model_key, free FROM savings_priced_models")
    return sorted((r["model_key"], r["free"]) for r in rows)


def _real_writer(store) -> MeteringSummaryProjectionWriter:
    """The real writer, its adapter seam bound to this test's schema."""
    writer = MeteringSummaryProjectionWriter.__new__(MeteringSummaryProjectionWriter)
    writer._db = cast(Any, _Reads(store))
    writer._standalone_bindings = None
    writer._coalescer = None
    writer._clock = None
    writer._run_blocking = None
    return writer


def _fold(tenant: uuid.UUID, records: tuple[ModelMeteringRecord, ...]):
    return ModelMeteringSummaryFoldRequest(
        tenant_id=str(tenant),
        records=records,
        baseline_model=PRICED,
        as_of=WHEN,
    )


@pytest.mark.integration
async def test_a_fold_with_no_runs_leaves_priced_models_untouched(store):
    """OMN-26444 (CI split 5 of run 46339754822): a fold that carries no run reads
    none, so the writer sends no fill and savings_priced_models keeps every row,
    while the fold itself still stores its rows on real Postgres."""
    before = await _seed_sentinel(store)
    tenant, _ = CASES["priced_positive"]

    result = await _real_writer(store)._project(_fold(tenant, ()))

    assert result["rows_upserted"] > 0, "positive control: the fold wrote its rows"
    assert await _priced_models(store) == before, "an empty fold touched the table"


@pytest.mark.integration
async def test_a_fold_with_runs_fills_priced_models(store):
    """F1, ruling (a): a fold that carries a run fills savings_priced_models from
    the manifest through the writer's own adapter on real Postgres before folding:
    the sentinel row is gone and the table is exactly the manifest's rows."""
    before = await _seed_sentinel(store)
    tenant, _ = CASES["priced_positive"]
    run = ModelMeteringRecord(
        correlation_id=str(uuid.uuid4()),
        occurred_at=WHEN - timedelta(hours=1),
        model=PRICED,
        tokens_in=10,
        tokens_out=10,
        spend_usd=Decimal("0.02"),
    )

    result = await _real_writer(store)._project(_fold(tenant, (run,)))

    manifest = sorted((key, bool(free)) for key, free in local_priced_models_rows())
    assert manifest, "positive control: the manifest names at least one model"
    assert result["rows_upserted"] > 0, "positive control: the fold wrote its rows"
    after = await _priced_models(store)
    assert after != before, "a fold with runs did not fill the table"
    assert after == manifest


# --- OMN-27499: a run on a customer's own key (BYOK) ---------------------------------
#
# The refresh also prices a run from its provider's catalogue, or models.dev, found by
# the backend delegated_to names, and from a metered cost on the tenant_overlay tier
# (OMN-27585). Each case goes through the real writer, which fills the prices and folds.


def _catalogue_pair(*, free: bool) -> tuple[str, str]:
    """The first (backend, model) the shipped catalogue declares at a zero, or a paid, price and the manifest does not name."""
    table = _load_table()
    return next(
        (backend.backend_id, price.model_name)
        for backend in load_byok_plan_catalog().values()
        for price in (backend.pricing, *backend.model_prices)
        if price is not None
        and (price.input_per_1m_usd == price.output_per_1m_usd == 0) is free
        and not price.model_name.endswith(":free")
        and table.get_entry(price.model_name) is None
        and table.get_entry(price.model_name.lower()) is None
    )


BYOK_PRICED = _catalogue_pair(free=False)
BYOK_FREE = _catalogue_pair(free=True)
#: A backend models.dev prices for, on a model only the test's own copy lists.
BYOK_BACKEND = "byok-openrouter"
BYOK_UNLISTED = "vendor/omn27499-unlisted-model"
_CENTS = Decimal("0.02")

# case: (delegated_to, model, cost, tier, cost source, backend_id, unpriced count)
BYOK_CASES: dict[str, tuple[str, str, Decimal, str, str, str | None, int]] = {
    "ac1_catalogue_priced": (
        *BYOK_PRICED,
        _CENTS,
        "cheap_cloud",
        "no_cost_model",
        None,
        0,
    ),
    "ac2_catalogue_free_positive_cost": (
        *BYOK_FREE,
        _CENTS,
        "cheap_cloud",
        "no_cost_model",
        None,
        1,
    ),
    "ac3_overlay_metered_no_backend": (
        BYOK_UNLISTED,
        BYOK_UNLISTED,
        _CENTS,
        TENANT_OVERLAY_TIER_NAME,
        "metered",
        None,
        0,
    ),
    # A model alone does not name a price: another provider does not list this one.
    # The pair of the provider that does is in the table by then, see the test.
    "priced_by_another_provider_only": (
        BYOK_BACKEND,
        BYOK_PRICED[1],
        _CENTS,
        "cheap_cloud",
        "no_cost_model",
        None,
        1,
    ),
    "stored_zero_on_a_catalogue_priced_model": (
        *BYOK_PRICED,
        Decimal("0"),
        "cheap_cloud",
        "no_cost_model",
        None,
        1,
    ),
    # A catalogue-free price comes before the overlay rule, as in priced_spend.
    "catalogue_free_on_the_metered_overlay": (
        *BYOK_FREE,
        _CENTS,
        TENANT_OVERLAY_TIER_NAME,
        "metered",
        None,
        1,
    ),
    "overlay_with_another_source": (
        BYOK_UNLISTED,
        BYOK_UNLISTED,
        _CENTS,
        TENANT_OVERLAY_TIER_NAME,
        "no_cost_model",
        None,
        1,
    ),
    "overlay_metered_zero": (
        BYOK_UNLISTED,
        BYOK_UNLISTED,
        Decimal("0"),
        TENANT_OVERLAY_TIER_NAME,
        "metered",
        None,
        1,
    ),
    # Catalogue model names are exact, unlike the manifest's lower-case fallback.
    "upper_case_catalogue_model": (
        BYOK_PRICED[0],
        BYOK_PRICED[1].upper(),
        _CENTS,
        "cheap_cloud",
        "no_cost_model",
        None,
        1,
    ),
    # The refresh does not select backend_id, so a backend named only there prices
    # nothing in the refresh, and the view must not price it either.
    "backend_named_only_in_backend_id": (
        BYOK_PRICED[1],
        BYOK_PRICED[1],
        _CENTS,
        "cheap_cloud",
        "no_cost_model",
        BYOK_PRICED[0],
        1,
    ),
}


async def _byok_run(
    conn: asyncpg.Connection,
    tenant: uuid.UUID,
    delegated_to: str,
    model: str,
    cost: Decimal,
    tier: str = "cheap_cloud",
    source: str = "no_cost_model",
    backend_id: str | None = None,
    at: datetime = WHEN,
) -> None:
    await conn.execute(
        """
        INSERT INTO delegation_events (
            correlation_id, session_id, tenant_id, task_type, delegated_to,
            model_name, quality_gate_passed, cost_usd, cost_savings_usd,
            tokens_input, tokens_output, timestamp, created_at,
            cost_measurement_source, data_source, cost_tier_name, cost_tier_type,
            backend_id
        ) VALUES ($1, $1, $2, 'research', $3, $4, TRUE, $5::numeric, 0, 10, 10, $6, $6,
                  $7, 'real', $8, '', $9)
        """,
        str(uuid.uuid4()),
        str(tenant),
        delegated_to,
        model,
        cost,
        at,
        source,
        tier,
        backend_id,
    )


async def _refresh_through_the_writer(
    writer: MeteringSummaryProjectionWriter,
    tenant: uuid.UUID | None,
    reason: EnumMeteringRefreshReason = EnumMeteringRefreshReason.DELEGATION_TERMINAL,
) -> dict[str, Any]:
    """One refresh of the tenant as a delegation terminal asks for it, fills included.

    With no tenant, a refresh that names none, as the schedule sends it.
    """
    writer._coalescer = MeteringRefreshCoalescer(timedelta(0))
    return await writer._refresh(
        ModelMeteringSummaryRefreshRequested(
            refresh_id=str(uuid.uuid4()),
            reason=reason,
            tenant_ids=None if tenant is None else (str(tenant),),
            days=None,
            requested_at=WHEN,
        )
    )


@pytest.mark.parametrize("case", list(BYOK_CASES))
async def test_a_byok_run_is_priced_alike_by_the_view_and_the_refresh(
    case: str, store: asyncpg.Connection
) -> None:
    *run, expected = BYOK_CASES[case]
    tenant = uuid.uuid4()
    if (run[0], run[1]) != BYOK_PRICED:
        # Another tenant's fill has stored a priced pair, so a view that matches
        # this run on part of the pair finds it and reads the run as priced.
        other = uuid.uuid4()
        await _byok_run(store, other, *BYOK_PRICED, _CENTS)
        await _refresh_through_the_writer(_real_writer(store), other)
        assert await _view_count(store, other) == 0, "control: the pair is stored"
    await _byok_run(store, tenant, *run)
    result = await _refresh_through_the_writer(_real_writer(store), tenant)
    assert result["tenants_refreshed"] == [str(tenant)], "control: the run was folded"
    view = await _view_count(store, tenant)
    refresh = await _refresh(tenant, store)
    assert (view, refresh) == (expected, expected), (case, view, refresh, expected)


def _models_dev(*models: str) -> ModelsDevIndex:
    """A models.dev copy that prices ``models`` above zero for OpenRouter."""
    provider = model_catalog.models_dev_provider_id("openrouter")
    assert provider is not None
    return ModelsDevIndex(
        models={(provider, m): {"cost": {"input": 1, "output": 2}} for m in models},
        fetched_at=WHEN.isoformat(),
        stale=False,
        error=None,
    )


async def test_a_price_withdrawn_later_leaves_the_run_unpriced_in_both_after_a_rebuild(
    store: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A price models.dev no longer states is dropped at the next fill, whichever tenant asks for it.

    ``_refresh`` folds every stored run again, as a backfill does. The next test shows a
    normal refresh, which does not.
    """
    tenant, other = uuid.uuid4(), uuid.uuid4()
    await _byok_run(store, tenant, BYOK_BACKEND, BYOK_UNLISTED, _CENTS)
    await _byok_run(store, other, *BYOK_PRICED, _CENTS)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: _models_dev(BYOK_UNLISTED)
    )
    await _refresh_through_the_writer(_real_writer(store), tenant)
    assert await _view_count(store, tenant) == await _refresh(tenant, store) == 0

    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: _models_dev("vendor/other")
    )
    await _refresh_through_the_writer(_real_writer(store), other)
    assert await _view_count(store, tenant) == await _refresh(tenant, store) == 1


async def _stored_count(conn: asyncpg.Connection, tenant: uuid.UUID) -> int:
    """The unpriced count the refresh stored, not one folded again for the test."""
    return int(
        await conn.fetchval(
            "SELECT runs_unknown_spend FROM metering_summary "
            "WHERE tenant_id::text = $1 AND window_kind = 'all'",
            str(tenant),
        )
    )


async def test_a_price_withdrawn_later_moves_the_view_but_not_the_stored_count_until_a_backfill(
    store: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A known limit: a normal refresh folds new runs only, so a run already folded keeps the price it had."""
    tenant, other = uuid.uuid4(), uuid.uuid4()
    await _byok_run(store, tenant, BYOK_BACKEND, BYOK_UNLISTED, _CENTS)
    await _byok_run(store, other, *BYOK_PRICED, _CENTS)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: _models_dev(BYOK_UNLISTED)
    )
    await _refresh_through_the_writer(_real_writer(store), tenant)
    counts = (await _view_count(store, tenant), await _stored_count(store, tenant))
    assert counts == (0, 0)

    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: _models_dev("vendor/other")
    )
    await _refresh_through_the_writer(_real_writer(store), other)
    counts = (await _view_count(store, tenant), await _stored_count(store, tenant))
    assert counts == (1, 0), "the next fill, another tenant's, moves the view alone"

    result = await _refresh_through_the_writer(_real_writer(store), tenant)
    assert result["tenants_unchanged"] == [str(tenant)]
    assert await _stored_count(store, tenant) == 0

    later = WHEN + timedelta(minutes=1)
    await _byok_run(store, tenant, BYOK_BACKEND, BYOK_UNLISTED, _CENTS, at=later)
    result = await _refresh_through_the_writer(_real_writer(store), tenant)
    assert result["tenants_refreshed"] == [str(tenant)]
    assert result["tenants_rebuilt_in_full"] == []
    counts = (await _view_count(store, tenant), await _stored_count(store, tenant))
    assert counts == (2, 1), "the new run is unpriced, the old one keeps its price"

    result = await _refresh_through_the_writer(
        _real_writer(store), tenant, EnumMeteringRefreshReason.BACKFILL
    )
    assert result["tenants_rebuilt_in_full"] == [str(tenant)]
    counts = (await _view_count(store, tenant), await _stored_count(store, tenant))
    assert counts == (2, 2)


async def test_an_unreadable_models_dev_keeps_held_prices_and_adds_none(
    store: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    held, new = uuid.uuid4(), uuid.uuid4()
    await _byok_run(store, held, BYOK_BACKEND, BYOK_UNLISTED, _CENTS)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: _models_dev(BYOK_UNLISTED)
    )
    await _refresh_through_the_writer(_real_writer(store), held)
    assert await _view_count(store, held) == 0

    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: model_catalog.EMPTY_INDEX
    )
    await _byok_run(store, new, BYOK_BACKEND, f"{BYOK_UNLISTED}-new", _CENTS)
    with caplog.at_level(logging.WARNING):
        await _refresh_through_the_writer(_real_writer(store), new)
    assert await _view_count(store, held) == 0, "a held price was dropped unread"
    assert await _view_count(store, new) == 1, "a pair was marked priced with no price"
    assert any("models.dev" in r.message for r in caplog.records)


async def test_runs_folded_with_no_price_readable_stay_counted_until_a_backfill(
    store: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A known limit: a price that can be read again moves the view, never the stored count.

    A pair first seen without a price is not held, so its price needs a fill that names it.
    """
    held, first_seen = uuid.uuid4(), uuid.uuid4()
    unseen = f"{BYOK_UNLISTED}-new"

    async def counts(tenant: uuid.UUID) -> tuple[int, int]:
        return await _view_count(store, tenant), await _stored_count(store, tenant)

    readable = _models_dev(BYOK_UNLISTED, unseen)
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: readable)
    await _byok_run(store, held, BYOK_BACKEND, BYOK_UNLISTED, _CENTS)
    await _refresh_through_the_writer(_real_writer(store), held)
    assert await counts(held) == (0, 0)

    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: model_catalog.EMPTY_INDEX
    )
    later = WHEN + timedelta(minutes=1)
    await _byok_run(store, held, BYOK_BACKEND, BYOK_UNLISTED, _CENTS, at=later)
    await _byok_run(store, first_seen, BYOK_BACKEND, unseen, _CENTS)
    await _refresh_through_the_writer(_real_writer(store), held)
    await _refresh_through_the_writer(_real_writer(store), first_seen)
    assert (await counts(held), await counts(first_seen)) == ((0, 1), (1, 1))

    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: readable)
    await _refresh_through_the_writer(_real_writer(store), held)
    assert (await counts(held), await counts(first_seen)) == ((0, 1), (1, 1))
    await _refresh_through_the_writer(_real_writer(store), first_seen)
    assert await counts(first_seen) == (0, 1)

    for tenant in (held, first_seen):
        await _refresh_through_the_writer(
            _real_writer(store), tenant, EnumMeteringRefreshReason.BACKFILL
        )
        assert await counts(tenant) == (0, 0)


class _WriterRoleReads(_Reads):
    """The writer's adapter surface as the shared lanes run it: the tenant in the
    row-level-security setting for one transaction, and the lane's own, if it has one,
    where none is named."""

    def __init__(self, conn, lane_tenant: uuid.UUID | None = None):
        super().__init__(conn)
        self._lane_tenant = "" if lane_tenant is None else str(lane_tenant)

    async def execute(self, query, *params, tenant=None):
        async with self._conn.transaction():
            await self._conn.execute(
                "SELECT set_config('app.tenant_id', $1, true)",
                tenant or self._lane_tenant,
            )
            return await super().execute(query, *params, tenant=tenant)


@asynccontextmanager
async def _under_the_writer_role(conn: asyncpg.Connection) -> AsyncIterator[None]:
    schema = await conn.fetchval("SELECT current_schema()")
    await conn.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO tenant_projection_writer')
    await conn.execute("SET ROLE tenant_projection_writer")
    try:
        yield
    finally:
        await conn.execute("RESET ROLE")


async def test_the_byok_fill_works_under_the_writer_role_and_row_level_security(
    store: asyncpg.Connection,
) -> None:
    """The writer sees a tenant's runs only under that tenant, so a fill that names none reads nothing."""
    tenant = uuid.uuid4()
    await _byok_run(store, tenant, *BYOK_PRICED, _CENTS)
    writer = _real_writer(store)
    writer._db = cast(Any, _WriterRoleReads(store))
    async with _under_the_writer_role(store):
        result = await _refresh_through_the_writer(writer, tenant)
    assert result["tenants_refreshed"] == [str(tenant)]
    assert await _view_count(store, tenant) == 0


async def test_a_scheduled_refresh_prices_the_runs_of_a_late_tenant(
    store: asyncpg.Connection,
) -> None:
    """A tenant is late when its terminal refresh ran before its run was stored. The next
    refresh that names no tenant folds it, so the fill must read its pairs too."""
    tenant = uuid.uuid4()
    writer = _real_writer(store)
    writer._db = cast(Any, _WriterRoleReads(store))
    async with _under_the_writer_role(store):
        early = await _refresh_through_the_writer(writer, tenant)
    assert early["tenants_without_runs"] == [str(tenant)]
    await _byok_run(store, tenant, *BYOK_PRICED, _CENTS)
    assert await _view_count(store, tenant) == 1, "control: no fill has read the pair"
    async with _under_the_writer_role(store):
        result = await _refresh_through_the_writer(
            writer, None, EnumMeteringRefreshReason.SCHEDULE
        )
    assert result["tenants_refreshed"] == [str(tenant)]
    assert await _view_count(store, tenant) == await _stored_count(store, tenant) == 0


async def test_a_scheduled_refresh_prices_the_runs_of_the_lanes_own_tenant(
    store: asyncpg.Connection,
) -> None:
    """A read that names no tenant runs under the lane's own, so the fill sees its runs."""
    tenant = uuid.uuid4()
    await _byok_run(store, tenant, *BYOK_PRICED, _CENTS)
    assert await _view_count(store, tenant) == 1, "control: no fill has read the pair"
    writer = _real_writer(store)
    writer._db = cast(Any, _WriterRoleReads(store, lane_tenant=tenant))
    async with _under_the_writer_role(store):
        result = await _refresh_through_the_writer(
            writer, None, EnumMeteringRefreshReason.SCHEDULE
        )
    assert result["tenants_refreshed"] == [str(tenant)]
    assert await _view_count(store, tenant) == await _stored_count(store, tenant) == 0


async def test_a_fold_command_prices_the_byok_runs_of_its_tenant(
    store: asyncpg.Connection,
) -> None:
    """The command that carries its runs fills the pairs its tenant's stored runs name."""
    tenant = uuid.uuid4()
    await _byok_run(store, tenant, *BYOK_PRICED, _CENTS)
    assert await _view_count(store, tenant) == 1, "control: no fill has read the pair"
    run = ModelMeteringRecord(
        correlation_id=str(uuid.uuid4()),
        occurred_at=WHEN,
        model=BYOK_PRICED[1],
        tokens_in=10,
        tokens_out=10,
        spend_usd=_CENTS,
    )
    result = await _real_writer(store)._project(_fold(tenant, (run,)))
    assert result["rows_upserted"] > 0, "control: the fold wrote its rows"
    assert await _view_count(store, tenant) == 0


async def test_the_refresh_still_folds_where_the_pairs_table_is_missing(
    store: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """The writer can reach a lane before migration 107 does: the fill fails and is logged, the refresh goes on."""
    tenant = uuid.uuid4()
    await _byok_run(store, tenant, *BYOK_PRICED, _CENTS)
    await store.execute("DROP TABLE savings_priced_byok_pairs CASCADE")
    with caplog.at_level(logging.ERROR):
        result = await _refresh_through_the_writer(_real_writer(store), tenant)
    assert result["tenants_refreshed"] == [str(tenant)]
    assert any("BYOK pair fill failed" in r.message for r in caplog.records)
