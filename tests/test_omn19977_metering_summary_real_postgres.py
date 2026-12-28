# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19977: prove the writer's real SQL with its migration in Postgres."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import _refuse_unbound_tenant_scoped_write
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_summary import (
    ModelCounterfactualBaseline,
    ModelMeteringRecord,
)
from omnimarket.nodes.node_projection_metering_summary import (
    ModelMeteringSummaryFoldRequest,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_projection_metering_summary import (
    HandlerProjectionMeteringSummary,
)

_MIGRATION_DIR = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_metering_summary"
    / "migrations"
)
# The table and every later column migration; 0001 is grants only and needs a
# role this disposable schema does not create.
_MIGRATIONS = tuple(
    _MIGRATION_DIR / name
    for name in (
        "0000_create_metering_summary.sql",
        "0002_metering_summary_savings_per_measured_run.sql",
        "0003_metering_summary_compression_and_cache_hit.sql",
        "0004_metering_summary_savings_pct.sql",
    )
)
_SCHEMA = "omn19977_metering_summary_write_path_test"


async def _connect_or_skip() -> asyncpg.Connection:
    password = os.environ.get("INTEGRATION_POSTGRES_PASSWORD", "")
    if not password:
        pytest.skip("INTEGRATION_POSTGRES_PASSWORD not set -- skipping DB proof")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    dsn = f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"
    try:
        return await asyncpg.connect(dsn)
    except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - infra
        pytest.skip(f"no reachable Postgres for metering-summary proof: {exc}")


def _scoped(statement: str) -> str:
    return statement.replace("public.", f"{_SCHEMA}.")


class _ScopedConnectionAdapter:
    """Run the writer's statements on a real connection in a disposable schema."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    async def execute_in_transaction(
        self, queries: list[tuple[str, tuple[Any, ...]]], *, tenant: str | None = None
    ) -> None:
        for query, params in queries:
            await self.execute(query, *params, tenant=tenant)

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        # The real adapter's refusal of an unbound tenant-scoped write (OMN-19513).
        _refuse_unbound_tenant_scoped_write(query, tenant)
        rows = await self._conn.fetch(_scoped(query), *params)
        return [dict(row) for row in rows]


def _scoped_writer(conn: asyncpg.Connection) -> MeteringSummaryProjectionWriter:
    """The real writer, its statements run on ``conn`` in the disposable schema."""
    writer = MeteringSummaryProjectionWriter.__new__(MeteringSummaryProjectionWriter)
    writer._db = _ScopedConnectionAdapter(conn)  # type: ignore[assignment]
    writer._standalone_bindings = None
    return writer


@pytest.mark.integration
async def test_replacement_and_replay_against_real_postgres() -> None:
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        first = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="unresolved-model",
            as_of=datetime(2026, 9, 28, 12, tzinfo=UTC),
        )
        query = f"SELECT * FROM {_SCHEMA}.metering_summary"
        assert (await writer._project(first))["rows_upserted"] == 1
        initial = await conn.fetch(query)
        assert len(initial) == 1
        assert initial[0]["as_of"] == first.as_of.isoformat()
        assert initial[0]["savings_usd"] is None

        second = first.model_copy(update={"as_of": first.as_of + timedelta(hours=1)})
        assert (await writer._project(second))["rows_upserted"] == 1
        replaced = await conn.fetch(query)
        assert len(replaced) == 1
        assert replaced[0]["as_of"] == second.as_of.isoformat()
        assert replaced[0]["savings_usd"] is None
        expected = HandlerProjectionMeteringSummary().handle(second).rows[0]
        assert dict(replaced[0]) == expected.model_dump(mode="json")

        assert (await writer._project(second))["rows_upserted"] == 1
        replayed = await conn.fetch(query)
        assert len(replayed) == 1
        assert dict(replayed[0]) == dict(replaced[0])
        assert replayed[0]["summary_json"].encode("utf-8") == replaced[0][
            "summary_json"
        ].encode("utf-8")

        other = second.model_copy(
            update={"tenant_id": "11111111-2222-5333-8444-555555555555"}
        )
        assert (await writer._project(other))["rows_upserted"] == 1
        assert (await writer._project(other))["rows_upserted"] == 1
        stored_by_tenant = {
            row["tenant_id"]: dict(row) for row in await conn.fetch(query)
        }
        expected_other = HandlerProjectionMeteringSummary().handle(other).rows[0]
        assert stored_by_tenant == {
            second.tenant_id: dict(replayed[0]),
            other.tenant_id: expected_other.model_dump(mode="json"),
        }
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()


@pytest.mark.integration
async def test_omn20009_the_writer_stores_the_saving_per_measured_run() -> None:
    """OMN-20009 G9: the served column is written by the real upsert."""
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        as_of = datetime(2026, 9, 28, 12, tzinfo=UTC)
        baseline = ModelCounterfactualBaseline(
            model="baseline-model",
            price_in_per_1k=Decimal("1"),
            price_out_per_1k=Decimal("2"),
            as_of="2026-09-01",
            pricing_manifest_version="1",
            source="pricing_manifest",
        )
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="baseline-model",
            baseline=baseline,
            as_of=as_of,
            records=tuple(
                ModelMeteringRecord(
                    correlation_id=f"run-{index}",
                    occurred_at=as_of - timedelta(hours=1, minutes=index),
                    model="local-a",
                    tokens_in=1000,
                    tokens_out=0,
                    spend_usd=Decimal(spend),
                )
                for index, spend in enumerate(("0", "0", "0.1"))
            ),
        )
        await writer._project(request)
        rows = await conn.fetch(
            f"SELECT window_kind, savings_usd, savings_per_measured_run_usd "
            f"FROM {_SCHEMA}.metering_summary WHERE window_kind = 'all'"
        )
        assert len(rows) == 1
        assert Decimal(rows[0]["savings_usd"]) == Decimal("2.9")
        assert rows[0]["savings_per_measured_run_usd"] == "0.966667"
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()


@pytest.mark.integration
async def test_omn20008_the_writer_stores_the_savings_share_of_the_baseline() -> None:
    """OMN-20008 AC5: the real upsert writes savings over counterfactual.

    The all row divides 2.9 by 3.0. The day with only a token-less measured run
    has a counterfactual of exactly 0 and stores NULL, and a replay rewrites
    the same text.
    """
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        as_of = datetime(2026, 9, 28, 12, tzinfo=UTC)
        records = [
            ModelMeteringRecord(
                correlation_id=f"run-{index}",
                occurred_at=as_of - timedelta(hours=1, minutes=index),
                model="local-a",
                tokens_in=1000,
                tokens_out=0,
                spend_usd=Decimal(spend),
            )
            for index, spend in enumerate(("0", "0", "0.1"))
        ]
        records.append(
            ModelMeteringRecord(
                correlation_id="run-zero-tokens",
                occurred_at=as_of - timedelta(days=2),
                model="local-a",
                tokens_in=0,
                tokens_out=0,
                spend_usd=Decimal("0"),
            )
        )
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="baseline-model",
            baseline=ModelCounterfactualBaseline(
                model="baseline-model",
                price_in_per_1k=Decimal("1"),
                price_out_per_1k=Decimal("2"),
                as_of="2026-09-01",
                pricing_manifest_version="1",
                source="pricing_manifest",
            ),
            as_of=as_of,
            records=tuple(records),
        )
        query = (
            f"SELECT window_kind, window_start, counterfactual_usd, savings_usd, "
            f"savings_pct_of_counterfactual FROM {_SCHEMA}.metering_summary "
            f"ORDER BY window_kind, window_start"
        )
        await writer._project(request)
        stored = [dict(row) for row in await conn.fetch(query)]
        by_window = {(r["window_kind"], r["window_start"]): r for r in stored}
        assert Decimal(by_window[("all", "")]["savings_usd"]) == Decimal("2.9")
        assert Decimal(by_window[("all", "")]["counterfactual_usd"]) == Decimal("3")
        assert by_window[("all", "")]["savings_pct_of_counterfactual"] == "0.966667"
        assert Decimal(by_window[("day", "2026-09-26")]["counterfactual_usd"]) == 0
        assert by_window[("day", "2026-09-26")]["savings_pct_of_counterfactual"] is None
        assert by_window[("day", "2026-09-28")]["savings_pct_of_counterfactual"] == (
            "0.966667"
        )

        await writer._project(request)
        assert [dict(row) for row in await conn.fetch(query)] == stored
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()


@pytest.mark.integration
async def test_omn24615_the_writer_counts_failed_runs_and_books_no_saving_for_them() -> (
    None
):
    """OMN-24615 AC1: a refused run is counted, in summary_json, and saves nothing.

    One run succeeded and one ended quality_gate_refused, each with 1000 tokens
    in and 0.1 spent at a baseline of 1 per 1k in: the stored saving is the
    successful run's 0.9 alone, both runs are measured, runs_failed is 1, and a
    replay rewrites the same row.
    """
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        as_of = datetime(2026, 9, 28, 12, tzinfo=UTC)
        records = tuple(
            ModelMeteringRecord(
                correlation_id=f"run-{cause or 'ok'}",
                occurred_at=as_of - timedelta(hours=1),
                model="local-a",
                tokens_in=1000,
                tokens_out=0,
                spend_usd=Decimal("0.1"),
                failure_cause=cause,
            )
            for cause in (None, "quality_gate_refused")
        )
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="baseline-model",
            baseline=ModelCounterfactualBaseline(
                model="baseline-model",
                price_in_per_1k=Decimal("1"),
                price_out_per_1k=Decimal("2"),
                as_of="2026-09-01",
                pricing_manifest_version="1",
                source="pricing_manifest",
            ),
            as_of=as_of,
            records=records,
        )
        query = (
            f"SELECT savings_usd, spend_usd, runs_measured, summary_json "
            f"FROM {_SCHEMA}.metering_summary WHERE window_kind = 'all'"
        )
        await writer._project(request)
        stored = dict(await conn.fetchrow(query))
        assert Decimal(stored["savings_usd"]) == Decimal("0.9")
        assert Decimal(stored["spend_usd"]) == Decimal("0.2")
        assert stored["runs_measured"] == 2
        assert json.loads(stored["summary_json"])["runs_failed"] == 1

        await writer._project(request)
        assert dict(await conn.fetchrow(query)) == stored
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()


@pytest.mark.integration
async def test_omn21288_the_stored_day_read_runs_on_the_real_table() -> None:
    """The incremental refresh's stored-day read binds its parameters on Postgres."""
    from omnimarket.nodes.node_projection_metering_summary.metering_incremental_refresh import (
        STORED_DAYS_SQL,
    )

    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="unresolved-model",
            as_of=datetime(2026, 9, 28, 12, tzinfo=UTC),
        )
        assert (await writer._project(request))["rows_upserted"] == 1
        # The fold of an empty snapshot stores the all row only: no day row matches.
        rows = await conn.fetch(
            _scoped(STORED_DAYS_SQL), "local", "unresolved-model", ["2026-09-28"]
        )
        assert rows == []
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()


@pytest.mark.integration
async def test_omn21288_the_stored_all_row_comes_from_the_shared_summary_row() -> None:
    """The writer's stored all row, built by summary_row, reads back on Postgres."""
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for migration in _MIGRATIONS:
            await conn.execute(_scoped(migration.read_text(encoding="utf-8")))
        writer = _scoped_writer(conn)
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="local",
            baseline_model="unresolved-model",
            as_of=datetime(2026, 9, 28, 12, tzinfo=UTC),
        )
        assert (await writer._project(request))["rows_upserted"] == 1
        row = await conn.fetchrow(
            f"SELECT window_kind, runs_total FROM {_SCHEMA}.metering_summary"
            " WHERE tenant_id = $1",
            "local",
        )
        assert row is not None
        assert row["window_kind"] == "all"
        assert row["runs_total"] == 0
    finally:
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()
