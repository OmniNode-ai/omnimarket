# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26444: AC1 — on a real Postgres, for each tenant, the shared savings view
public.projection_delegation_savings column unpriced_call_count must equal
runs_unknown_spend from the shared metering refresh over the same
delegation_events rows."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from omnimarket.handlers.savings_priced_models_fill import (
    refresh_shared_priced_models,
)
from omnimarket.models.model_local_install_schema import local_priced_models_rows
from omnimarket.models.model_metering_summary_refresh_requested import (
    EnumMeteringRefreshReason,
    ModelMeteringSummaryRefreshRequested,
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
from omnimarket.nodes.node_projection_metering_summary.models import (
    ModelMeteringRecord,
)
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
    if case == "experiment":
        # OMN-23169: a tenant whose only run is synthetic has no savings row at all.
        rows = await store.fetchval(
            f"SELECT COUNT(*) FROM {SAVINGS} WHERE tenant_id = $1", str(tenant)
        )
        assert rows == 0
        view = 0
    else:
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
