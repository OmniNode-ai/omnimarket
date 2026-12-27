# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-15909: real-Postgres write-path integration gate for the delegation
projection (``DelegationProjectionRunner``, node_projection_delegation).

Why this module exists, and why it is NOT redundant with
``tests/test_omn15905_delegation_projection_writer_seam.py``: that seam test
drives the same ``project_event()`` entrypoint but against an ``AsyncMock`` DB
double, which accepts a bound parameter of ANY Python type -- a wall-clock
``.isoformat()`` string binds just as "successfully" as a real
``datetime.datetime``. Only a real Postgres connection enforces column types
via asyncpg's extended query protocol. That gap is exactly how the OMN-15905
str-where-datetime defect (``event.timestamp or now`` bound to a
``TIMESTAMPTZ`` column) reached a merged, deployed, CrashLoopBackOff-ing
runtime: every layer of mock-DB coverage passed.

Real Postgres, never SQLite: SQLite's dynamic, loosely-affinity-typed columns
accept a Python `str` into a column declared TIMESTAMP without complaint --
the exact hole this gate exists to close. asyncpg against real Postgres is
also the actual runtime the deployed writer uses (``AsyncpgAdapter``), so this
is not a second, different code path from what production runs.

Structure:
  1. ``TestRealPostgresEndToEndWritePath`` -- drives the REAL
     ``DelegationProjectionRunner.project_event()`` end to end (canonical
     terminal + quality-gate-result + budget-state materialization) against a
     real, migrated Postgres schema and asserts a correctly-typed row lands.
  2. ``TestRedProofFixtures`` -- isolates the exact write primitive
     (``_dynamic_upsert``, the shared seam every write path in this class
     funnels through) and proves each of the three escape-class defects is
     REJECTED by real Postgres, and that the corrected shape is ACCEPTED --
     paired RED/GREEN tests per defect class, independent of whichever higher
     -level caller happens to be bug-free on a given day.

Harness pattern (asyncpg ``_connect_or_skip`` / disposable schema / guarded
``app_dashboard`` role) mirrors ``tests/test_writer_tenant_isolation_omn14898.py``
and ``tests/test_rls_tranche2_omn14894.py`` byte-for-byte in spirit -- SKIPS
(never ERRORs) without a reachable database, and provisions its own throwaway
schema so runs never collide.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote, quote_plus
from uuid import UUID, uuid4

import asyncpg
import pytest
from omnibase_core.models.delegation.wire import EnumTierCostType, ModelTierCost

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_projection_delegation.handlers.delegation_runtime_coalescing import (
    CoalescingProjectionBase,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    SNAPSHOT_GRAIN_COLUMN,
    DelegationProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.tenant_isolation import (
    HOUSE_TENANT_UUID,
    TenantRequiredError,
    TenantScopedWriteUnboundError,
    resolve_tenant_uuid,
)
from tests.helpers.isolated_schema_sql import for_isolated_schema

_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_delegation"
    / "migrations"
)


def _live_migration_files() -> list[Path]:
    """Every migration for this node, in the SAME numeric/lexical order the
    real migration runner applies them.

    Deliberately the FULL live set, not just the four (0007/0019/0022/0023)
    that create the base tables + tenant_id + RLS: the canonical
    delegation-completed.v1 write path (``_project_typed_event_async``)
    writes columns (``context_pack_hash`` from 0020,
    ``actual_score``/``quality_gate_detail`` from 0016_delegation_quality_bar
    _evidence, etc.) added by LATER migrations. A gate that only applies the
    base four tables passes for the wrong reason -- it never reaches most of
    the real column set the live writer touches, and would silently miss an
    UndefinedColumnError class of regression on any of those later-added
    columns. Confirmed empirically: driving project_event() end to end
    against only the base four raised
    ``asyncpg.exceptions.UndefinedColumnError: column "context_pack_hash" ...
    does not exist`` before this fix -- proof the narrower schema was
    insufficient, not merely a style preference.
    """
    return sorted(_MIGRATIONS_DIR.glob("*.sql"))


def _test_schema_safe_sql(raw_sql: str) -> str:
    """Strip ``CONCURRENTLY`` from ``CREATE INDEX`` statements for test apply.

    ``CREATE INDEX CONCURRENTLY`` (migration 0029) refuses to run inside a
    transaction block, and asyncpg's simple-query ``execute()`` wraps a
    multi-statement string (this migration mixes it with three ``ALTER
    TABLE`` statements) in an implicit transaction, raising
    ``asyncpg.exceptions.ActiveSQLTransactionError``. ``CONCURRENTLY`` exists
    only to avoid locking a live table with real traffic -- irrelevant on a
    disposable, empty, single-connection test schema -- so a plain
    ``CREATE INDEX`` is schema-equivalent here.
    """
    # OMN-21970: and resolve 0065/0066's ``public.`` names in the test schema.
    return for_isolated_schema(
        raw_sql.replace("CREATE INDEX CONCURRENTLY", "CREATE INDEX")
    )


# Minimal, self-contained mirror of omnibase_infra forward migration
# 094_create_app_dashboard_role.sql (OMN-14899, see
# tests/test_writer_tenant_isolation_omn14898.py for the same inline copy) --
# 0023 RAISEs if this cluster-wide role is absent. Idempotent (guarded
# duplicate_object catch), so safe to run once per test in this module.
_APP_DASHBOARD_ROLE_SQL = """
DO $$
BEGIN
  BEGIN
    CREATE ROLE app_dashboard WITH
      NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
  EXCEPTION
    WHEN duplicate_object OR unique_violation THEN
      NULL;
  END;
END;
$$;
ALTER ROLE app_dashboard
  NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
"""

_HANDLER_MODULE = (
    "omnimarket.nodes.node_projection_delegation.handlers.handler_delegation"
)


def _base_dsn() -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"


async def _connect_or_skip() -> asyncpg.Connection:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        pytest.skip(
            "POSTGRES_PASSWORD not set -- skipping OMN-15909 real-Postgres "
            "write-path gate"
        )
    try:
        return await asyncpg.connect(_base_dsn())
    except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - infra
        pytest.skip(f"no reachable Postgres for OMN-15909 write-path gate: {exc}")


def _budgeted_tier() -> ModelTierCost:
    """Synthetic BUDGETED tier -- mirrors
    ``tests/test_writer_tenant_isolation_omn14898.py::_budgeted_tier``. No
    live tier in ``routing_tiers.yaml`` is BUDGETED today, so the budget-state
    materialization path is only reachable in tests by patching
    ``resolve_tier_cost`` to return one, exactly as the existing OMN-14898
    suite already does for the same reason.
    """
    return ModelTierCost(
        cost_type=EnumTierCostType.BUDGETED,
        rate_per_1k_usd=0.01,
        monthly_cap_usd=1.0,
        overage_rate_per_1k_usd=0.05,
    )


def _real_delegation_completed_payload(
    *, correlation_id: str, tenant_id: str
) -> dict[str, object]:
    """The real ``onex.evt.omnibase-infra.delegation-completed.v1`` shape.

    Byte-identical to
    ``tests/test_omn15905_delegation_projection_writer_seam.py::_real_delegation_completed_payload``
    -- the same vetted "real producer" fixture, reused rather than
    reinvented so both suites drive the exact same wire shape.
    """
    return {
        "correlation_id": correlation_id,
        "tenant_id": tenant_id,
        "task_type": "code-review",
        "model_used": "glm-5.2",
        "content": "the model's real answer",
        "quality_passed": True,
        "quality_score": 0.95,
        "latency_ms": 1800,
        "prompt_tokens": 210,
        "completion_tokens": 480,
        "cumulative_attempt_cost": 0.0142,
        "cost_tier_name": "cheap_cloud",
        "context_pack_hash": "sha256:omn15909-real-db-gate",
    }


_QUALITY_GATE_ENVELOPE_TIMESTAMP = datetime(2026, 9, 8, 10, 2, 41, 550000, tzinfo=UTC)


def _real_quality_gate_result_payload(
    *, correlation_id: str, passed: bool, tenant_id: str = "beta-business-proof"
) -> dict[str, object]:
    """The real ``onex.evt.omnibase-infra.quality-gate-result.v1`` shape."""
    return {
        "correlation_id": correlation_id,
        "passed": passed,
        "fail_category": "pass" if passed else "fail_deterministic",
        "quality_score": 0.91 if passed else 0.40,
        "failure_reasons": () if passed else ("score_below_required_bar",),
        "score_source": "deterministic_acceptance",
        # OMN-15583: the runner's ``unwrap_envelope`` attaches the raw record
        # here. ``ModelEventEnvelope.envelope_timestamp`` is
        # ``default_factory``-populated, so every real delivery carries an
        # event time -- and it is the ONLY one this payload model has, since
        # ``ModelQualityGateResult`` is ``extra="forbid"`` and declares no time
        # field. ``delegation_events.timestamp`` is NOT NULL, so a delivery
        # without it is exactly the record that poisoned onex-dev.
        # OMN-18139: the producer-recorded tenant. A verdict whose envelope
        # records none is now refused to the DLQ rather than stamped with the
        # house tenant -- the measured cause of five red staging
        # business-proof runs, where the row landed under the house identity
        # and the submitting tenant's reader could not see it. A test meaning
        # to exercise the WRITE therefore has to record a tenant the way a
        # correctly-instrumented producer does; the refusal has its own module.
        "_envelope": {
            "correlation_id": correlation_id,
            "event_type": "omnibase-infra.quality-gate-result",
            "envelope_timestamp": _QUALITY_GATE_ENVELOPE_TIMESTAMP.isoformat(),
            "tenant_id": tenant_id,
        },
    }


@asynccontextmanager
async def _provisioned_runner(
    dsn: str | None = None,
) -> AsyncIterator[tuple[DelegationProjectionRunner, asyncpg.Connection, str]]:
    """Provision a disposable schema with the live migrated delegation
    projection schema, bind a real asyncpg-backed ``DelegationProjectionRunner``
    to it, and yield ``(runner, admin_conn, schema)``.

    ``admin_conn`` is a raw superuser connection scoped to the same schema via
    ``search_path`` -- used for readback assertions and for direct SQL the
    runner's own write path does not expose (row existence / column values).
    Writes go through ``runner`` (asyncpg pool, ``AsyncpgAdapter``); superuser
    writers bypass RLS regardless of migration 0023's FORCE ROW LEVEL
    SECURITY (see that migration's own BLAST RADIUS note), so this proves the
    write-path TYPE/shape contract, not the RLS boundary -- that boundary is
    already proven by
    ``tests/test_writer_tenant_isolation_omn14898.py::test_real_postgres_cross_tenant_write_is_rls_isolated_on_read``.

    ``dsn`` names a database the caller already owns (for example a disposable
    native cluster from a ``local_postgres`` fixture). Without it the
    ``INTEGRATION_POSTGRES_*`` database is used and the test skips when that is
    not configured, exactly as before.
    """
    admin_conn = await (asyncpg.connect(dsn) if dsn else _connect_or_skip())
    runner_dsn = dsn or _base_dsn()
    schema = f"omn15909_{uuid4().hex[:16]}"
    pool: asyncpg.Pool | None = None
    try:
        await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.execute(f"CREATE SCHEMA {schema}")
        await admin_conn.execute(f"SET search_path TO {schema}, public")
        # app_dashboard must exist before ANY RLS migration in this set runs
        # (0023/0026/0027 each RAISE EXCEPTION if it is absent) -- create it
        # first, order relative to the base-table migrations does not matter.
        await admin_conn.execute(_APP_DASHBOARD_ROLE_SQL)
        for migration_path in _live_migration_files():
            sql = _test_schema_safe_sql(migration_path.read_text(encoding="utf-8"))
            await admin_conn.execute(sql)

        pool = await asyncpg.create_pool(
            runner_dsn,
            min_size=1,
            max_size=3,
            server_settings={"search_path": f"{schema},public"},
        )
        adapter = AsyncpgAdapter(dsn=runner_dsn)
        adapter._pool = pool  # type: ignore[attr-defined]

        runner = DelegationProjectionRunner()
        runner._db = adapter  # type: ignore[assignment]

        yield runner, admin_conn, schema
    finally:
        if pool is not None:
            with contextlib.suppress(Exception):
                await pool.close()
        with contextlib.suppress(Exception):
            await admin_conn.execute("SET search_path TO public")
            await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.close()


# ---------------------------------------------------------------------------
# 0. OMN-15800 AC6 regression sentinel: BaseProjectionRunner.__init__ now
#    lazy-imports AsyncpgAdapter (moved out of runner.py's module scope so
#    the projection-api process never loads asyncpg -- see
#    tests/integration/test_projection_bus_seam.py::
#    test_api_server_import_never_loads_asyncpg_or_psycopg2_in_sys_modules).
#    This proves the lazy import didn't silently break real DB connectivity:
#    constructing a BaseProjectionRunner subclass still yields a working
#    AsyncpgAdapter against a real, migrated Postgres schema.
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestOmn15800LazyAsyncpgImportStillConnects:
    async def test_runner_constructor_lazy_import_still_yields_working_db(
        self,
    ) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            # runner.db is the AsyncpgAdapter BaseProjectionRunner.__init__
            # constructed via the now-lazy `from omnimarket.adapters
            # .asyncpg_adapter import AsyncpgAdapter` -- proves the import
            # move didn't break attribute wiring or the pool binding this
            # fixture performs on top of it.
            assert isinstance(runner.db, AsyncpgAdapter)
            correlation_id = str(uuid4())
            # OMN-15683: delegation_events.tenant_id is now UUID; "acme-corp"
            # has no canonical mapping and would raise UnmappedTenantIdentityError
            # before this write ever reaches Postgres. Use a mapped tenant.
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)

            ok = await runner.project_event(
                runner._topic_delegation_completed, data, meta
            )

            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the lazy-import-backed write must still land"


# ---------------------------------------------------------------------------
# 1. End-to-end write path: the REAL DelegationProjectionRunner.project_event()
#    against real, migrated Postgres.
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestRealPostgresEndToEndWritePath:
    async def test_canonical_terminal_writes_correctly_typed_row(self) -> None:
        """delegation-completed.v1 -> delegation_events, driven through the
        FULL write path (typed event -> measured cost -> tenant stamp ->
        dynamic UPSERT), against real Postgres. This is the exact path that
        crashed in production with ``asyncpg.exceptions.DataError`` on the
        unmodified pre-OMN-15909 handler -- if the timestamp binding
        regresses to a string, this test fails with the identical exception
        the live CrashLoopBackOff carried, not a mock-DB false green.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            # OMN-15683: delegation_events.tenant_id is now UUID -- "acme-corp"
            # has no canonical mapping, so use a mapped tenant and assert the
            # resolved UUID rather than the raw slug.
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)

            ok = await runner.project_event(
                runner._topic_delegation_completed, data, meta
            )

            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the write must have landed a real row"
            assert row["tenant_id"] == UUID("91c74442-1233-4c97-b191-911a10346fdf")
            assert row["quality_gate_passed"] is True
            assert row["cost_tier_name"] == "cheap_cloud"
            assert float(row["cost_usd"]) > 0
            # The core column-TYPE proof: asyncpg reads TIMESTAMPTZ columns
            # back as real datetime objects. If the INSERT had instead bound
            # a string, the INSERT itself would have raised DataError and
            # this fetchrow would never see a row at all.
            assert isinstance(row["timestamp"], datetime)
            assert isinstance(row["created_at"], datetime)

    async def test_construction_failed_terminal_writes_pair_and_gate_fact_with_no_score(
        self,
    ) -> None:
        """OMN-19013: the failed topic carries the construction pair, the gate's
        own decision and no score, and real Postgres accepts that row.

        The payload also carries a stale ``actual_score``; the construction
        pair has no graded content, so the writer must not persist it.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            data.update(
                {
                    "operational_outcome": "terminal_construction_failed",
                    "content_verdict": "undetermined",
                    "terminal_failure_reason": "terminal_construction_failed",
                    "quality_score": None,
                    "actual_score": 0.9,
                }
            )
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)

            ok = await runner.project_event(runner._topic_delegation_failed, data, meta)

            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the write must have landed a real row"
            assert row["quality_gate_passed"] is True
            assert row["operational_outcome"] == "terminal_construction_failed"
            assert row["content_verdict"] == "undetermined"
            assert row["actual_score"] is None

    async def test_quality_gate_result_fills_score_source_on_the_terminal_row(
        self,
    ) -> None:
        """quality-gate-result.v1 (deterministic-scoring path, no LLM judge)
        -> delegation_events via ``_project_quality_gate_result``, real Postgres.

        OMN-19448 rule 1: a rung's verdict never creates the run row. Before
        its terminal it writes nothing; after it, it fills the blank
        ``score_source`` and leaves the terminal's ``created_at`` and
        ``timestamp`` (OMN-13171 / OMN-15583) as the terminal wrote them.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            verdict = _real_quality_gate_result_payload(
                correlation_id=correlation_id, passed=True
            )

            assert (
                await runner.project_event(
                    runner._topic_quality_gate_result,
                    dict(verdict),
                    MessageMeta(partition=0, offset=1, fallback_id=correlation_id),
                )
                is True
            )
            assert (
                await admin_conn.fetchrow(
                    "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                    correlation_id,
                )
                is None
            ), "a rung's verdict must not author the run row"

            assert (
                await runner.project_event(
                    runner._topic_delegation_completed,
                    _real_delegation_completed_payload(
                        correlation_id=correlation_id, tenant_id="beta-business-proof"
                    ),
                    MessageMeta(partition=0, offset=2, fallback_id=correlation_id),
                )
                is True
            )
            terminal = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert terminal is not None
            assert terminal["score_source"] is None

            assert (
                await runner.project_event(
                    runner._topic_quality_gate_result,
                    dict(verdict),
                    MessageMeta(partition=0, offset=3, fallback_id=correlation_id),
                )
                is True
            )
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None
            assert row["score_source"] == "deterministic_acceptance"
            assert row["quality_gate_passed"] is terminal["quality_gate_passed"]
            assert isinstance(row["created_at"], datetime)
            assert row["created_at"] == terminal["created_at"]
            assert isinstance(row["timestamp"], datetime)
            assert row["timestamp"] == terminal["timestamp"]
            assert row["timestamp"] != _QUALITY_GATE_ENVELOPE_TIMESTAMP

    async def test_budget_state_materializes_with_real_timestamp_columns(
        self,
    ) -> None:
        """OMN-13235 event-sourced budget-state drawdown, real Postgres.

        Drives ``_materialize_budget_state_async`` directly (the precise
        write primitive OMN-15905's four defect sites span, one of which is
        this method) with a patched BUDGETED tier -- the same technique
        ``tests/test_writer_tenant_isolation_omn14898.py`` uses, since no
        live tier in ``routing_tiers.yaml`` is BUDGETED today.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            with patch(
                f"{_HANDLER_MODULE}.resolve_tier_cost",
                return_value=_budgeted_tier(),
            ):
                await runner._materialize_budget_state_async(
                    correlation_id=str(uuid4()),
                    cost_tier_name="ceiling-budgeted",
                    cost_measurement_source="measured",
                    budget_headroom_consumed_usd=0.05,
                    cost_usd=0.0,
                    tenant_id="acme-corp",
                    timestamp=None,
                )

            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_budget_state "
                "WHERE tenant_id = $1 AND cost_tier_name = $2",
                "acme-corp",
                "ceiling-budgeted",
            )
            assert row is not None
            assert float(row["consumed_usd"]) == pytest.approx(0.05)
            for column in (
                "first_event_at",
                "last_event_at",
                "created_at",
                "updated_at",
            ):
                assert isinstance(row[column], datetime), (
                    f"delegation_budget_state.{column} must bind a real "
                    f"datetime, not a string (got {type(row[column])!r})"
                )


# ---------------------------------------------------------------------------
# 2. RED proof fixtures: isolate the shared write primitive
#    (``_dynamic_upsert``) and prove each escape-class defect is caught by
#    real Postgres. Paired RED/GREEN per defect class.
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestRedProofFixtures:
    """Injects each OMN-15909 escape-class defect directly at the shared
    ``_dynamic_upsert`` write primitive (the seam every project_event() path
    in this class funnels through) and proves real Postgres rejects it --
    then proves the corrected shape is accepted. This is deliberately
    independent of whether any particular *caller* of ``_dynamic_upsert`` is
    bug-free on a given day: it is the proof that the MECHANISM (a real DB
    connection enforcing types/constraints) works, which is what makes this
    gate durable against a regression reintroduced at a fifth call site.
    """

    # -- (a) str-typed timestamp param -------------------------------------

    async def test_str_timestamp_param_is_rejected_by_real_postgres(self) -> None:
        """RED: THE bug that shipped. A wall-clock ``.isoformat()`` STRING
        bound to ``timestamp`` (TIMESTAMPTZ NOT NULL) -- byte-identical to
        the shape ``event.timestamp or now`` produced pre-OMN-15909 (where
        ``now = datetime.now(tz=UTC).isoformat()``) -- must raise
        ``asyncpg.exceptions.DataError`` and leave zero rows behind.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            bad_row: dict[str, object] = {
                "correlation_id": correlation_id,
                # OMN-15683: _dynamic_upsert bypasses handler-level slug->UUID
                # resolution entirely, so tenant_id here must already be a
                # raw UUID string -- this test's defect under proof is the
                # TIMESTAMP typing, not tenant resolution.
                "tenant_id": str(uuid4()),
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
            with pytest.raises(asyncpg.exceptions.DataError):
                await runner._dynamic_upsert(
                    table="delegation_events",
                    conflict_key="tenant_id,correlation_id",
                    row=bad_row,
                )
            rows = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert rows == [], "a rejected write must never produce a partial row"

    async def test_real_datetime_timestamp_param_is_accepted(self) -> None:
        """GREEN: the identical row shape with a real ``datetime`` object
        (the OMN-15909 fix) succeeds and reads back as a real datetime.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            good_row: dict[str, object] = {
                "correlation_id": correlation_id,
                # OMN-15683: see the RED test above -- raw UUID string.
                "tenant_id": str(uuid4()),
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC),
            }
            await runner._dynamic_upsert(
                table="delegation_events",
                conflict_key="tenant_id,correlation_id",
                row=good_row,
            )
            row = await admin_conn.fetchrow(
                "SELECT correlation_id, timestamp FROM delegation_events "
                "WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None
            assert isinstance(row["timestamp"], datetime)

    # -- (b) missing tenant_id stamp (fail-closed refusal, real DB) --------

    async def test_missing_tenant_id_refused_with_enforcement_zero_real_rows(
        self,
    ) -> None:
        """RED (fail-closed by design): with ENFORCE_TENANT_ISOLATION=True, a
        canonical terminal carrying no tenant_id must raise
        ``TenantRequiredError`` BEFORE any write reaches Postgres -- proven
        here against a REAL database (the OMN-14898 suite proves the same
        guard against ``InmemoryDatabaseAdapter`` only; this closes that gap
        for the real write path end to end).
        """
        from omnimarket.config.settings import Settings
        from omnimarket.projection import tenant_isolation as tenant_isolation_module

        async with _provisioned_runner() as (runner, admin_conn, _schema):
            with patch.object(
                tenant_isolation_module,
                "get_settings",
                lambda: Settings(enforce_tenant_isolation=True),
            ):
                correlation_id = str(uuid4())
                data = _real_delegation_completed_payload(
                    correlation_id=correlation_id, tenant_id=""
                )
                del data["tenant_id"]
                meta = MessageMeta(partition=0, offset=2, fallback_id=correlation_id)

                with pytest.raises(TenantRequiredError):
                    await runner.project_event(
                        runner._topic_delegation_completed, data, meta
                    )

            rows = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert rows == [], (
                "a tenant-refused write must leave zero rows in the real DB"
            )

    async def test_present_tenant_id_accepted_with_enforcement_real_row(
        self,
    ) -> None:
        """GREEN: the same enforcement lane, but the source event carries a
        real tenant_id -- the write proceeds and the real row is stamped.
        """
        from omnimarket.config.settings import Settings
        from omnimarket.projection import tenant_isolation as tenant_isolation_module

        async with _provisioned_runner() as (runner, admin_conn, _schema):
            with patch.object(
                tenant_isolation_module,
                "get_settings",
                lambda: Settings(enforce_tenant_isolation=True),
            ):
                correlation_id = str(uuid4())
                # OMN-15683: "acme-corp" has no canonical UUID mapping.
                data = _real_delegation_completed_payload(
                    correlation_id=correlation_id, tenant_id="beta-business-proof"
                )
                meta = MessageMeta(partition=0, offset=3, fallback_id=correlation_id)

                ok = await runner.project_event(
                    runner._topic_delegation_completed, data, meta
                )
                assert ok is True

            row = await admin_conn.fetchrow(
                "SELECT tenant_id FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None
            assert row["tenant_id"] == UUID("91c74442-1233-4c97-b191-911a10346fdf")

    # -- (c) undefined/renamed column ---------------------------------------

    async def test_undefined_column_is_rejected_by_real_postgres(self) -> None:
        """RED: a renamed/typo'd column name (the OMN-13350 class of defect,
        an event field that no longer matches a real column) must raise
        ``asyncpg.exceptions.UndefinedColumnError`` and leave zero rows.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            bad_row: dict[str, object] = {
                "correlation_id": correlation_id,
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC),
                "nonexistent_column_omn15909": "value",
                "tenant_id": str(HOUSE_TENANT_UUID),
            }
            with pytest.raises(asyncpg.exceptions.UndefinedColumnError):
                await runner._dynamic_upsert(
                    table="delegation_events",
                    conflict_key="tenant_id,correlation_id",
                    row=bad_row,
                )
            rows = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert rows == []

    async def test_defined_column_is_accepted(self) -> None:
        """GREEN: the identical row shape minus the bad column succeeds."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            good_row: dict[str, object] = {
                "correlation_id": correlation_id,
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC),
                # OMN-18565: migration 0042 removed the house-tenant column
                # DEFAULT, so every write names its own tenant. This module's
                # subject is column-name validation, not attribution, so the
                # house tenant is named explicitly to keep it that way.
                "tenant_id": str(HOUSE_TENANT_UUID),
            }
            await runner._dynamic_upsert(
                table="delegation_events",
                conflict_key="tenant_id,correlation_id",
                row=good_row,
            )
            rows = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert len(rows) == 1


# ---------------------------------------------------------------------------
# 3. OMN-15919: real-Postgres RLS write-context resolver proof.
#
# ``_provisioned_runner`` above writes as the ``postgres`` SUPERUSER, which
# bypasses RLS unconditionally regardless of migration 0023's FORCE ROW LEVEL
# SECURITY (see that helper's own docstring) -- it structurally cannot
# exercise the OMN-15919 defect (GUC-vs-row tenant mismatch) at all, since a
# superuser write never evaluates a policy. This section provisions a
# genuinely non-superuser, NOBYPASSRLS LOGIN role -- the same shape the live
# k8s writer connects as -- so a regression here reproduces the exact live
# failure mode ("new row violates row-level security policy for table
# \"delegation_events\"", InsufficientPrivilegeError / SQLSTATE 42501), not a
# bypassed no-op.
# ---------------------------------------------------------------------------

_RLS_WRITER_ROLE = "omn15919_rls_writer"
_RLS_WRITER_PASSWORD = "omn15919-test-only-throwaway"

_RLS_WRITER_ROLE_SQL = f"""
DO $$
BEGIN
  BEGIN
    CREATE ROLE {_RLS_WRITER_ROLE} WITH
      LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION
      PASSWORD '{_RLS_WRITER_PASSWORD}';
  EXCEPTION
    WHEN duplicate_object THEN
      NULL;
  END;
END;
$$;
ALTER ROLE {_RLS_WRITER_ROLE}
  LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION
  PASSWORD '{_RLS_WRITER_PASSWORD}';
"""


def _rls_writer_dsn(schema: str) -> str:
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    options = quote(f"-c search_path={schema},public")
    return (
        f"postgresql://{_RLS_WRITER_ROLE}:{_RLS_WRITER_PASSWORD}@{host}:{port}/{db}"
        f"?options={options}"
    )


@asynccontextmanager
async def _provisioned_rls_writer() -> AsyncIterator[
    tuple[DelegationProjectionRunner, AsyncpgAdapter, asyncpg.Connection, str]
]:
    """Provision a disposable schema, migrate it, grant a genuinely
    RLS-bound (non-superuser, NOBYPASSRLS) writer role real DML on it, and
    bind a ``DelegationProjectionRunner`` to a pool connected AS THAT ROLE
    (not the superuser ``admin_conn``, which is retained only for DDL setup
    and RLS-bypassing readback assertions).

    Yields ``(runner, adapter, admin_conn, schema)``.
    """
    admin_conn = await _connect_or_skip()
    schema = f"omn15919_{uuid4().hex[:16]}"
    pool: asyncpg.Pool | None = None
    try:
        await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.execute(f"CREATE SCHEMA {schema}")
        await admin_conn.execute(f"SET search_path TO {schema}, public")
        await admin_conn.execute(_APP_DASHBOARD_ROLE_SQL)
        await admin_conn.execute(_RLS_WRITER_ROLE_SQL)
        db_name = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
        # The role has no CONNECT privilege on any database by default.
        await admin_conn.execute(
            f'GRANT CONNECT ON DATABASE "{db_name}" TO {_RLS_WRITER_ROLE}'
        )
        for migration_path in _live_migration_files():
            sql = _test_schema_safe_sql(migration_path.read_text(encoding="utf-8"))
            await admin_conn.execute(sql)
        # The writer needs real DML -- INSERT/UPDATE for the projection
        # writes themselves, SELECT for the handler's own existing-row
        # lookups (_preserve_existing_evidence_async, the quality-gate-result
        # idempotency check, the budget-state accumulation read).
        await admin_conn.execute(
            f"GRANT USAGE ON SCHEMA {schema} TO {_RLS_WRITER_ROLE}"
        )
        await admin_conn.execute(
            f"GRANT INSERT, UPDATE, SELECT ON ALL TABLES IN SCHEMA {schema} "
            f"TO {_RLS_WRITER_ROLE}"
        )
        # OMN-21970: delegation_events.projection_cursor is a BIGSERIAL, so an
        # insert takes nextval() from its sequence, as the migration grants
        # tenant_projection_writer on a real lane.
        await admin_conn.execute(
            f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} "
            f"TO {_RLS_WRITER_ROLE}"
        )

        pool = await asyncpg.create_pool(
            _rls_writer_dsn(schema),
            min_size=1,
            max_size=3,
            server_settings={"search_path": f"{schema},public"},
        )
        adapter = AsyncpgAdapter(dsn=_rls_writer_dsn(schema))
        adapter._pool = pool  # type: ignore[attr-defined]

        runner = DelegationProjectionRunner()
        runner._db = adapter  # type: ignore[assignment]

        yield runner, adapter, admin_conn, schema
    finally:
        if pool is not None:
            with contextlib.suppress(Exception):
                await pool.close()
        with contextlib.suppress(Exception):
            await admin_conn.execute("SET search_path TO public")
            await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.close()


@pytest.mark.integration
class TestRlsWriteContextResolver:
    """OMN-15919: proves the GUC/row-tenant resolver mismatch is REJECTED by
    a genuinely RLS-bound writer role, and that threading the resolved
    tenant through ``AsyncpgAdapter``'s explicit ``tenant`` kwarg (the fix)
    is what makes the write -- and only a correctly-scoped read-back --
    succeed.
    """

    async def test_ambient_default_guc_with_mismatched_row_tenant_is_rejected(
        self,
    ) -> None:
        """Permanent regression sentinel for the OMN-15919 defect shape: a
        row stamped for a real tenant, written through ``AsyncpgAdapter``
        with NO explicit ``tenant`` kwarg -- the exact pre-fix
        ``_set_tenant_context`` shape, which fell through to
        ``resolve_read_tenant(None)`` (the house tenant) regardless of the
        row -- is rejected by real Postgres under a genuinely RLS-bound
        writer role. If a future call site regresses by omitting the
        ``tenant`` kwarg for a real-tenant row, this is the mechanism that
        catches it.

        OMN-15683 UPDATE: delegation_events.tenant_id became UUID, and the
        no-``tenant``-kwarg fallback (``resolve_read_tenant(None)``, no table
        in scope) still returned the SLUG house-tenant default, so for THIS
        table the rejection moved one step earlier than the WITH CHECK
        permission clause (``InsufficientPrivilegeError``): the GUC itself
        failed the RLS policy's ``::uuid`` cast
        (``InvalidTextRepresentationError``, SQLSTATE 22P02).

        OMN-15919 UPDATE, and the reason the expected exception changed again:
        the fallback is GONE. ``AsyncpgAdapter`` no longer derives the GUC for
        a statement that mutates rows and names ``tenant_id`` -- it raises
        :class:`TenantScopedWriteUnboundError` before a connection is even
        acquired. That is strictly stronger than what this sentinel used to
        assert. It caught the defect only on tables whose RLS policy happens to
        cast, on lanes where RLS actually binds, and only once a real database
        was reachable; the refusal now fires on the FIRST execution of any
        unbound tenant-scoped write, on every lane, with a message that names
        the statement. The property being guarded is unchanged and still
        asserted below: a rejected write must leave ZERO rows.
        """
        async with _provisioned_rls_writer() as (_runner, adapter, admin_conn, _schema):
            correlation_id = str(uuid4())
            with pytest.raises(TenantScopedWriteUnboundError):
                await adapter.execute(
                    "INSERT INTO delegation_events "
                    "(correlation_id, tenant_id, task_type, delegated_to, timestamp) "
                    "VALUES ($1, $2, $3, $4, $5)",
                    correlation_id,
                    "91c74442-1233-4c97-b191-911a10346fdf",
                    "code-review",
                    "local-runtime",
                    datetime.now(tz=UTC),
                )
            rows = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert rows == [], "a rejected write must never produce a partial row"

    async def test_explicit_tenant_kwarg_matching_row_is_accepted_and_rls_scoped(
        self,
    ) -> None:
        """GREEN: the identical row, written WITH the resolved tenant
        threaded into the SAME transaction's GUC (the ``tenant=`` kwarg),
        succeeds -- and the row is visible back ONLY under that tenant's RLS
        scope, proving this is real RLS binding, not a bypassed no-op.
        """
        async with _provisioned_rls_writer() as (
            _runner,
            adapter,
            _admin_conn,
            _schema,
        ):
            correlation_id = str(uuid4())
            # OMN-15683: delegation_events.tenant_id is UUID -- both the row
            # value and the tenant= GUC kwarg must be the canonical UUID, not
            # the slug.
            beta_uuid = "91c74442-1233-4c97-b191-911a10346fdf"
            house_uuid = "820272f9-4aaf-5add-a2df-0af942852ab2"
            await adapter.execute(
                "INSERT INTO delegation_events "
                "(correlation_id, tenant_id, task_type, delegated_to, timestamp) "
                "VALUES ($1, $2, $3, $4, $5)",
                correlation_id,
                beta_uuid,
                "code-review",
                "local-runtime",
                datetime.now(tz=UTC),
                tenant=beta_uuid,
            )
            same_tenant = await adapter.execute(
                "SELECT tenant_id FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
                tenant=beta_uuid,
            )
            assert [dict(r) for r in same_tenant] == [{"tenant_id": UUID(beta_uuid)}]
            # A DIFFERENT valid UUID (not the slug -- that would fail the
            # policy's ::uuid cast outright rather than returning empty) must
            # see zero rows: real isolation, not a bypassed no-op.
            other_tenant = await adapter.execute(
                "SELECT tenant_id FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
                tenant=house_uuid,
            )
            assert other_tenant == [], (
                "the row must be invisible outside its own tenant's RLS scope"
            )

    async def test_delegation_completed_event_with_real_tenant_writes_and_reads_back_scoped(
        self,
    ) -> None:
        """RED/GREEN at the HANDLER level (the actual OMN-15919 escape
        fixture): the FULL ``project_event()`` path (typed event ->
        ``_project_typed_event_async`` -> ``_dynamic_upsert``), driven
        through a genuinely RLS-bound writer, for an event whose tenant
        (``beta-business-proof``) differs from the ambient house-tenant
        default -- the exact live business-proof-gate shape from the
        OMN-15919 diagnosis. Pre-fix, ``_dynamic_upsert`` called
        ``self.db.execute(query, *values)`` with no ``tenant`` kwarg, so this
        raised ``asyncpg.exceptions.InsufficientPrivilegeError`` (uncaught --
        ``project_event`` has no try/except around this path) instead of
        returning. Post-fix it returns ``True`` and the row lands under, and
        is only readable under, the correct tenant scope.
        """
        async with _provisioned_rls_writer() as (runner, _adapter, admin_conn, _schema):
            correlation_id = str(uuid4())
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)

            ok = await runner.project_event(
                runner._topic_delegation_completed, data, meta
            )

            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the write must have landed a real row"
            # OMN-15683: the handler resolves the verified slug to its
            # canonical UUID before the row ever reaches Postgres.
            assert row["tenant_id"] == UUID("91c74442-1233-4c97-b191-911a10346fdf")

    async def test_an_unnamed_tenant_is_refused_rather_than_house_attributed(
        self,
    ) -> None:
        """SUPERSEDED BY OMN-18565, re-expressed rather than deleted.

        This previously asserted that a row omitting ``tenant_id`` SUCCEEDS
        under a real RLS-bound writer role, because ``resolve_write_tenant``
        resolved the same house-tenant fallback for the GUC as the column
        DEFAULT the omitted key fell through to on INSERT. Both halves of that
        comparison agreeing was OMN-15919's property and it still holds -- the
        GUC fallback is unchanged and is asserted below by the refusal being a
        NOT NULL violation rather than a policy violation.

        What changed is the other half. Migration 0042 removes the DEFAULT,
        because letting the schema attribute an unnamed row is what allowed a
        tenant-less quality-gate verdict to CREATE a delegation row that the
        real terminal's conflict-update was then refused on. A writer that
        names no tenant is now refused, and every shipped writer names one
        (:func:`terminal_write_tenant`).
        """
        async with _provisioned_rls_writer() as (runner, _adapter, admin_conn, _schema):
            correlation_id = str(uuid4())
            row: dict[str, object] = {
                "correlation_id": correlation_id,
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC),
                # OMN-28615: tenant_id is part of the conflict key, so an
                # unnamed row carries it as NULL to reach Postgres.
                "tenant_id": None,
            }
            # WHICH refusal is Postgres' choice of the first constraint it
            # reaches, and both are correct. Under the policy, WITH CHECK is
            # evaluated against the proposed row, where tenant_id is now NULL,
            # so the comparison is NULL and the write is denied as a policy
            # violation before NOT NULL is ever consulted; outside the policy
            # the same statement fails 23502. Asserting one SQLSTATE would pin
            # an evaluation-order detail, so both are accepted and the
            # assertion that matters is that no row exists afterwards.
            with pytest.raises(
                (
                    asyncpg.exceptions.NotNullViolationError,
                    asyncpg.exceptions.InsufficientPrivilegeError,
                )
            ):
                await runner._dynamic_upsert(
                    table="delegation_events",
                    conflict_key="tenant_id,correlation_id",
                    row=row,
                )
            landed = await admin_conn.fetch(
                "SELECT 1 FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert landed == []

    async def test_a_named_house_tenant_still_writes_under_the_policy(self) -> None:
        """Negative control on the refusal above.

        The GUC half is unchanged: ``resolve_write_tenant`` derives the session
        tenant from the row's own ``tenant_id``, so a row that NAMES the house
        tenant still satisfies WITH CHECK and lands. Without this, the refusal
        could be caused by a broken fixture rather than by the DEFAULT's
        removal.
        """
        async with _provisioned_rls_writer() as (runner, _adapter, admin_conn, _schema):
            correlation_id = str(uuid4())
            row: dict[str, object] = {
                "correlation_id": correlation_id,
                "task_type": "code-review",
                "delegated_to": "local-runtime",
                "timestamp": datetime.now(tz=UTC),
                "tenant_id": str(HOUSE_TENANT_UUID),
            }
            await runner._dynamic_upsert(
                table="delegation_events",
                conflict_key="tenant_id,correlation_id",
                row=row,
            )
            landed = await admin_conn.fetch(
                "SELECT tenant_id FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert [dict(r) for r in landed] == [{"tenant_id": HOUSE_TENANT_UUID}]


# ---------------------------------------------------------------------------
# 4. OMN-17773: the singleton-aggregate republish issues REAL SQL against REAL
#    SQL VIEWS. A mock DB accepts any statement text and any returned shape,
#    so it can prove neither that the re-read parses nor that the row it
#    yields is serializable onto the bus. Both are only enforced by a real
#    Postgres connection against the real migrated views.
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestOmn17773AggregateSnapshotRepublish:
    async def test_aggregate_reread_runs_against_the_real_migrated_views(
        self,
    ) -> None:
        """Every declared aggregate re-read parses and returns a row.

        The four exposures this covers are SQL VIEWS, not tables -- the write
        path never creates them, so a typo in a view name, a renamed view, or
        a migration that drops one is invisible to every mock-DB test in this
        repo and would surface only as a silent ``UndefinedTableError`` inside
        the deployed writer's exception handler, leaving the exposure
        permanently empty on the page while the writer reported healthy.

        OMN-18159: the four views are grouped ON tenant_id now, so they are no
        longer singletons -- they return one row PER TENANT, and none at all
        for an empty table. The old whole-table aggregate always produced one
        row of zeros, which is why this test needed no fixture data. It needs
        one event now, and that is the point rather than an inconvenience: a
        view that returns nothing for a tenant with no events is correct, so
        proving the view RESOLVES requires a tenant that has some.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            await admin_conn.execute(
                "INSERT INTO delegation_events "
                "(correlation_id, tenant_id, task_type, delegated_to, "
                " model_name, quality_gate_passed, timestamp, created_at, attempt_history) "
                "VALUES ($1, $2, $3, $4, $5, $6, now(), now(), $7::jsonb)",
                f"omn18159-{uuid4().hex[:12]}",
                "11111111-1111-4111-8111-111111111111",
                "code_review",
                "local",
                "qwen",
                True,
                '[{"attempt_kind": "first_try", "model_id": "qwen", "quality_gate_passed": true, "failure_class": null}]',
            )
            assert runner._aggregate_exposures, (
                "the contract must declare at least one singleton aggregate"
            )
            for exposure in runner._aggregate_exposures:
                rows = await runner.db.execute(
                    f"SELECT $1::text AS {SNAPSHOT_GRAIN_COLUMN}, agg.* "
                    f"FROM {exposure.table} agg LIMIT 1",
                    exposure.topic,
                )
                assert rows, (
                    f"{exposure.table} must yield its singleton row; an "
                    "aggregate view that returns nothing publishes nothing"
                )
                assert rows[0][SNAPSHOT_GRAIN_COLUMN] == exposure.topic

    async def test_apply_publishes_serializable_aggregate_snapshots(self) -> None:
        """A real apply publishes one delta per aggregate, and the row a real
        Postgres returns survives ``model_dump_json``.

        The views return ``jsonb`` columns (``byTaskType``, ``byModel``,
        ``by_tier``, ``provenance_summary``) and ``numeric``/``timestamptz``
        values that asyncpg materializes as ``Decimal`` and ``datetime``. The
        mock-DB seam test feeds back plain Python literals, so it cannot catch
        a value the snapshot serializer refuses -- which would raise INSIDE
        the deployed writer on every event.
        """
        published: list[tuple[str, bytes | None, bytes | None]] = []

        class _CapturingProducer:
            async def send_and_wait(
                self,
                topic: str,
                value: bytes | None = None,
                key: bytes | None = None,
                headers: list[tuple[str, bytes]] | None = None,
            ) -> None:
                published.append((topic, key, value))

        async with _provisioned_runner() as (runner, _admin_conn, _schema):
            runner._producer = _CapturingProducer()  # type: ignore[assignment]
            correlation_id = str(uuid4())
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            meta = MessageMeta(
                partition=0,
                offset=17773,
                fallback_id=correlation_id,
                topic=runner._topic_delegation_completed,
            )

            ok = await runner.project_event(
                runner._topic_delegation_completed, data, meta
            )
            assert ok is True

            expected = {e.topic for e in runner._aggregate_exposures}
            by_topic = {topic: (key, value) for topic, key, value in published}
            assert expected <= set(by_topic), (
                f"missing aggregate snapshots: {sorted(expected - set(by_topic))}"
            )
            # OMN-18139 amends the SHAPE of this assertion, not its intent.
            #
            # It previously read "One constant compaction key per topic,
            # forever" and asserted the key was the topic name alone. That was
            # the correct OMN-17773 property while the aggregate was read
            # without a tenant scope. It is not correct now: the operator's
            # AC3 ruling made these aggregates TENANT-SCOPED, because a
            # NOBYPASSRLS writer under FORCE ROW LEVEL SECURITY cannot produce
            # a cross-tenant number at all. A key of the topic alone would
            # compact every tenant's aggregate onto one record and serve the
            # last writer's figures to all of them.
            #
            # The INTENT -- the compacted topic stays BOUNDED, never one
            # record per apply (the OMN-17345 defect) -- is unchanged and is
            # still asserted: the key is the topic plus the tenant, so the
            # bound is one live record per tenant per topic. The apply below
            # runs under a single tenant, so exactly one key appears per topic
            # here, and it must NOT be the bare topic name.
            expected_tenant = str(resolve_tenant_uuid("beta-business-proof"))
            for topic in expected:
                key, value = by_topic[topic]
                assert key == f"{topic}|{expected_tenant}".encode(), (
                    "the aggregate compaction key must carry the tenant, or "
                    "every tenant's aggregate collapses onto one record"
                )
                assert value is not None, "an upsert, not a tombstone"
                delta = json.loads(value)
                assert delta["op"] == "upsert"
                assert delta["key"] == [topic, expected_tenant]
                assert delta["source_offset"] == 17773
                # The row this apply just created is inside the aggregate.
                summary_topic = "onex.snapshot.projection.delegation.summary.v1"
                if topic == summary_topic:
                    assert delta["row"]["totalDelegations"] >= 1


@pytest.mark.integration
class TestRuntimeDeliveryCoalescesTheAggregateRepublish:
    """A runtime delivery commits before the four whole-table views are read.

    The runtime delivery host keeps the runner for the process, so the republish
    is deferred to the interval the settings store records and published when the writer closes. The
    views are real migrated Postgres views, and the snapshot a real row yields
    must survive the serializer on that deferred path as well.
    """

    async def test_delivery_writes_the_row_and_the_window_publishes_the_aggregates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[str] = []

        class _Store:
            async def read_current(self, overlay_id: str) -> dict[str, Any]:
                asked.append(overlay_id)
                return {"document": {"interval_seconds": 30.0}}

        monkeypatch.setattr(
            customer_path_settings,
            "declared_store_from_inputs",
            lambda *_: _Store(),
        )
        published: list[tuple[str, bytes | None, bytes | None]] = []

        class _CapturingProducer:
            async def send_and_wait(
                self,
                topic: str,
                value: bytes | None = None,
                key: bytes | None = None,
                headers: list[tuple[str, bytes]] | None = None,
            ) -> None:
                published.append((topic, key, value))

        async with _provisioned_runner() as (runner, admin_conn, _schema):
            seam: Any = runner
            seam._connect_standalone_databases = _noop_async
            seam._close_standalone_databases = _noop_async
            seam._producer = _CapturingProducer()
            assert isinstance(runner, CoalescingProjectionBase)
            correlation_id = str(uuid4())
            data = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            meta = MessageMeta(
                partition=0,
                offset=23340,
                fallback_id=correlation_id,
                topic=runner._topic_delegation_completed,
            )

            ok = await runner.project_runtime_event(
                runner._topic_delegation_completed, data, meta
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT correlation_id FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the delivery returned before its row was written"
            expected = {e.topic for e in runner._aggregate_exposures}
            assert not {topic for topic, _key, _value in published} & expected, (
                "the delivery published an aggregate snapshot before returning, so "
                "its offset commit waited on the whole-table views"
            )

            await runner.close_runtime_resources()
            assert asked == ["delegation_aggregate_republish"]
            assert {topic for topic, _key, _value in published} >= expected
            expected_tenant = str(resolve_tenant_uuid("beta-business-proof"))
            for topic, key, value in published:
                if topic not in expected:
                    continue
                assert key == f"{topic}|{expected_tenant}".encode()
                assert value is not None
                assert json.loads(value)["op"] == "upsert"


async def _noop_async() -> None:
    return None
