# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23347: the overview's aggregate reads answer well inside the dashboard's 5 s.

The local dashboard gives up on a read after 5 s. Seven overview exposures are
views over ``delegation_events`` (about 100k rows on the dev lane), and a read
of one evaluated the whole aggregate three times: the per-key skip scan names
the relation in its anchor, in a recursive step that finds nothing, and in the
per-key lookup. Measured on the dev lane at 2026-11-09 13:52Z the reads took
1.6 to 17 s.

The data below is recorded: ``EXPLAIN (ANALYZE)`` of one evaluation of each
view as the API's role reads it, on the dev lane's ``omnidash_analytics``
holding 102,584 ``delegation_events`` rows (2026-11-09). The fake connection
charges that recorded cost to a virtual clock once for each time the read's SQL
names the view, so a read's duration here is the recorded database time.

Failure modes these tests are written against:

* F1 a view is evaluated more than once per read;
* F2 a second read within the held window evaluates the view again;
* F3 a read past the held window waits for the refresh instead of answering;
* F4 concurrent readers of a cold view each start their own evaluation;
* F5 a failed refresh drops the held window or answers an error;
* F6 a view that declares a cursor (delegation.daily) is read by the base
  class as a walk, so every page evaluates it again.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_projection_query_api_effect.ports import (
    derived_row_source,
)
from omnimarket.nodes.node_projection_query_api_effect.ports.derived_row_source import (
    DEFAULT_DERIVED_READ_MAX_STALE_SECONDS,
    DEFAULT_DERIVED_READ_TTL_SECONDS,
    DerivedReadRowSource,
    DerivedWindowCache,
)
from omnimarket.projection.discovery import parse_order_by_clauses
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.read_page import read_projection_page
from omnimarket.projection.table_reader import DEFAULT_DSN_ENV

_TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
#: The dashboard's local read timeout (omnidash LOCAL_READ_TIMEOUT_MS = 5000).
_DASHBOARD_TIMEOUT_SECONDS = 5.0
#: The bound this fix holds a held read to.
_BUDGET_SECONDS = 2.0

#: view -> seconds of one evaluation, recorded on the dev lane 2026-11-09.
_RECORDED_EVALUATION_SECONDS: dict[str, float] = {
    "projection_delegation_summary": 0.431,
    "projection_delegation_token_usage": 0.342,
    "projection_delegation_model_routing": 2.404,
    "projection_delegation_quality_gate": 0.222,
    "projection_delegation_daily": 0.134,
    "projection_delegation_savings": 0.503,
    "projection_cost_savings_overview": 0.633,
}
#: view -> seconds the recursive per-key read took through the API before the
#: fix (best of three reads at 2026-11-09T13:52Z).
_RECORDED_BEFORE_SECONDS: dict[str, float] = {
    "projection_delegation_summary": 1.606,
    "projection_delegation_token_usage": 5.195,
    "projection_delegation_model_routing": 3.548,
    "projection_delegation_quality_gate": 1.581,
    "projection_delegation_daily": 0.870,
    "projection_delegation_savings": 8.395,
    "projection_cost_savings_overview": 4.409,
}
_COLUMNS = ("tenant_id", "total", "latest_projection_updated_at")


def _cfg(view: str) -> ProjectionTableConfig:
    return ProjectionTableConfig(
        topic=f"onex.snapshot.projection.{view}.v1",
        table=view,
        schema_name="public",
        relation_schema="public",
        columns=_COLUMNS,
        order_by="latest_projection_updated_at DESC",
        order_by_spec=parse_order_by_clauses(
            "latest_projection_updated_at DESC", _COLUMNS
        ),
        freshness_column="latest_projection_updated_at",
        limit=1,
        bus_backed=True,
        key_columns=("snapshot_grain", "tenant_id"),
        tenant_column="tenant_id",
    )


@dataclass
class _Clock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now


class _Database:
    """A database whose views cost what the lab recorded, on a virtual clock."""

    def __init__(self, clock: _Clock, view: str) -> None:
        self.clock = clock
        self.view = view
        self.evaluations = 0
        self.fail = False
        self.total = 1
        self.relkind = "v"
        self.reads: list[str] = []
        self.newest: datetime | None = None
        self.rows_served = 1

    def window(self) -> list[dict[str, Any]]:
        return [
            {
                "tenant_id": _TENANT,
                "total": self.total,
                "latest_projection_updated_at": self.newest,
            }
        ] * self.rows_served

    def evaluate(self, sql: str) -> None:
        """Charge the recorded cost once for each time ``sql`` names the view."""
        evaluations = sql.count(f'"public"."{self.view}"')
        self.evaluations += evaluations
        self.clock.now += evaluations * _RECORDED_EVALUATION_SECONDS[self.view]

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield _Connection(self)


class _Connection:
    def __init__(self, database: _Database) -> None:
        self._db = database

    @asynccontextmanager
    async def transaction(self, *, readonly: bool = False) -> Any:
        yield

    async def execute(self, sql: str, *params: Any) -> str:
        return "OK"

    async def fetchval(self, sql: str, *params: Any) -> Any:
        if "relkind" in sql:
            return self._db.relkind
        if f'"public"."{self._db.view}"' in sql:
            self._db.evaluate(sql)
            return self._db.newest
        return list(_COLUMNS)

    async def fetch(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        if "unique" in sql.lower() or "indisunique" in sql:
            return []
        self._db.reads.append(sql)
        # Yield to the loop once, as a real query does, so that concurrent
        # readers interleave.
        await asyncio.sleep(0)
        if self._db.fail:
            raise OSError("database went away")
        self._db.evaluate(sql)
        return self._db.window()


class _Source(DerivedReadRowSource):
    """The row source over the fake database instead of a connection pool."""

    def __init__(self, database: _Database) -> None:
        super().__init__(environ={DEFAULT_DSN_ENV: "postgresql://unused/db"})
        self._database = database

    async def _pool(self, cfg: ProjectionTableConfig) -> Any:
        return self._database


def _source(clock: _Clock, database: _Database) -> DerivedReadRowSource:
    source = _Source(database)
    source._derived_windows = DerivedWindowCache(
        ttl_seconds=DEFAULT_DERIVED_READ_TTL_SECONDS,
        max_stale_seconds=DEFAULT_DERIVED_READ_MAX_STALE_SECONDS,
        clock=clock,
    )
    return source


async def _read(source: DerivedReadRowSource, cfg: ProjectionTableConfig) -> list[Any]:
    return await source.rows(cfg, order_spec=cfg.order_by_spec, tenant_id=_TENANT)


_VIEWS = sorted(_RECORDED_EVALUATION_SECONDS)


@pytest.mark.parametrize("view", _VIEWS)
async def test_a_cold_read_evaluates_the_view_once(view: str) -> None:
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)

    started = clock.now
    await _read(source, cfg)

    assert database.evaluations == 1
    assert clock.now - started == pytest.approx(_RECORDED_EVALUATION_SECONDS[view])
    assert clock.now - started < _DASHBOARD_TIMEOUT_SECONDS / 2


@pytest.mark.parametrize("view", _VIEWS)
async def test_a_read_inside_the_held_window_costs_the_database_nothing(
    view: str,
) -> None:
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)
    await _read(source, cfg)

    before = (clock.now, database.evaluations)
    for _ in range(5):
        rows = await _read(source, cfg)

    assert (clock.now, database.evaluations) == before
    assert len(rows) == 1
    assert clock.now - before[0] < _BUDGET_SECONDS


async def test_every_overview_view_answers_inside_the_budget_once_one_read_has_run() -> (
    None
):
    """The recorded cold cost of each view, then the held read, against 2 s."""
    held_over_budget = []
    for view in _VIEWS:
        clock = _Clock()
        database = _Database(clock, view)
        source = _source(clock, database)
        cfg = _cfg(view)
        await _read(source, cfg)
        started = clock.now
        await _read(source, cfg)
        if clock.now - started >= _BUDGET_SECONDS:
            held_over_budget.append(view)
    assert held_over_budget == []


async def test_the_recursive_per_key_read_is_the_recorded_cost_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The injected break: the relation is read as a table, as before the fix.

    The per-key skip scan then names the view three times, so a read charges
    three evaluations and the views the dashboard timed out on read over the
    budget again. This is the red the fix turns green.
    """
    monkeypatch.setattr(derived_row_source, "DERIVED_RELKINDS", frozenset())
    over_budget = []
    for view in _VIEWS:
        clock = _Clock()
        database = _Database(clock, view)
        source = _source(clock, database)
        cfg = _cfg(view)
        started = clock.now
        await _read(source, cfg)
        await _read(source, cfg)
        assert database.evaluations == 6, "two reads, three evaluations each"
        if (clock.now - started) / 2 >= _BUDGET_SECONDS:
            over_budget.append(view)
    assert "projection_delegation_model_routing" in over_budget
    assert len(over_budget) >= 1


def test_the_before_record_is_the_dashboard_timeout_the_ticket_names() -> None:
    over = [v for v, s in _RECORDED_BEFORE_SECONDS.items() if s > _BUDGET_SECONDS]
    assert len(over) == 4, "four views read over 2 s even at their best of three"
    assert max(_RECORDED_BEFORE_SECONDS.values()) > _DASHBOARD_TIMEOUT_SECONDS


async def test_a_read_past_the_ttl_answers_the_held_rows_and_refreshes() -> None:
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)
    await _read(source, cfg)
    database.total = 2
    clock.now += DEFAULT_DERIVED_READ_TTL_SECONDS + 1

    started = clock.now
    stale = await _read(source, cfg)

    assert stale[0]["total"] == 1, "the held rows answer; no wait for the refresh"
    assert clock.now == started
    for _ in range(5):
        await asyncio.sleep(0)
    assert database.evaluations == 2
    assert (await _read(source, cfg))[0]["total"] == 2


async def test_a_read_past_the_stale_bound_waits_for_the_refresh() -> None:
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)
    await _read(source, cfg)
    database.total = 3
    clock.now += DEFAULT_DERIVED_READ_MAX_STALE_SECONDS + 1

    rows = await _read(source, cfg)

    assert rows[0]["total"] == 3


async def test_concurrent_readers_of_a_cold_view_share_one_evaluation() -> None:
    view = "projection_delegation_savings"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)

    answers = await asyncio.gather(*(_read(source, cfg) for _ in range(8)))

    assert database.evaluations == 1
    assert all(len(rows) == 1 for rows in answers)


async def test_a_failed_refresh_keeps_the_held_rows_and_the_next_read_retries() -> None:
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)
    await _read(source, cfg)
    clock.now += DEFAULT_DERIVED_READ_TTL_SECONDS + 1
    database.fail = True

    held = await _read(source, cfg)
    for _ in range(5):
        await asyncio.sleep(0)

    assert held[0]["total"] == 1
    database.fail = False
    database.total = 5
    await _read(source, cfg)
    for _ in range(5):
        await asyncio.sleep(0)
    assert (await _read(source, cfg))[0]["total"] == 5


async def test_a_table_is_never_held() -> None:
    """A real table keeps the skip scan and answers fresh on every read."""
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)

    database.relkind = "r"
    await _read(source, cfg)
    await _read(source, cfg)

    assert database.evaluations == 6


async def test_a_ttl_of_zero_holds_nothing() -> None:
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    source._derived_windows = DerivedWindowCache(
        ttl_seconds=0, max_stale_seconds=0, clock=clock
    )
    cfg = _cfg(view)

    await _read(source, cfg)
    await _read(source, cfg)

    assert database.evaluations == 2


async def test_a_view_is_read_in_one_pass_and_a_table_keeps_the_skip_scan() -> None:
    view = "projection_delegation_summary"
    relation = f'"public"."{view}"'
    clock = _Clock()
    database = _Database(clock, view)
    cfg = _cfg(view)

    await _read(_source(clock, database), cfg)
    database.relkind = "r"
    await _read(_source(clock, database), cfg)

    derived, table = database.reads
    assert derived.count(relation) == 1
    assert "DISTINCT ON" in derived
    assert "WITH RECURSIVE" not in derived
    assert table.count(relation) == 3
    assert "WITH RECURSIVE" in table


async def test_a_walk_or_a_filter_is_read_by_the_base_source_not_held() -> None:
    view = "projection_delegation_summary"
    clock = _Clock()
    database = _Database(clock, view)
    source = _source(clock, database)
    cfg = _cfg(view)

    for _ in range(2):
        await source.rows(
            cfg,
            order_spec=cfg.order_by_spec,
            tenant_id=_TENANT,
            correlation_id="abc",
        )

    assert database.evaluations == 6, "two filtered reads, three evaluations each"


_DAILY = "projection_delegation_daily"
_NEWEST = datetime(2026, 12, 22, 17, 47, 18, tzinfo=UTC)


def _cursor_cfg(view: str = _DAILY) -> ProjectionTableConfig:
    """An exposure shaped like delegation.daily.v1: one row per tenant and a cursor."""
    return _cfg(view).model_copy(
        update={"cursor_column": "latest_projection_updated_at"}
    )


async def _page(source: DerivedReadRowSource, cfg: ProjectionTableConfig) -> Any:
    """One HTTP page read of ``cfg``, as the API's routes make it."""
    return await read_projection_page(
        cfg.topic,
        topic_map={cfg.topic: cfg},
        source=source,
        since=None,
        limit=None,
        order=None,
        order_by=None,
        correlation_id=None,
        tenant=_TENANT,
    )


async def test_overview_latency_of_a_cursor_view_page_is_one_pass_then_held() -> None:
    clock = _Clock()
    database = _Database(clock, _DAILY)
    database.newest = _NEWEST
    source = _source(clock, database)
    cfg = _cursor_cfg()

    cold = await _page(source, cfg)
    assert database.evaluations == 1
    before = clock.now
    held = await _page(source, cfg)

    assert (cold.status_code, held.status_code) == (200, 200)
    assert database.evaluations == 1
    assert clock.now == before
    assert held.body["rows"] == cold.body["rows"]
    assert held.body["latest_event_at"] == _NEWEST.isoformat()


async def test_overview_latency_of_a_cursor_view_walk_keeps_ascending_order() -> None:
    clock = _Clock()
    database = _Database(clock, _DAILY)
    cfg = _cursor_cfg()

    await _source(clock, database).rows(
        cfg, order_spec=cfg.order_by_spec, tenant_id=_TENANT, selection="walk"
    )

    (sql,) = database.reads
    assert "DISTINCT ON" in sql
    assert 'ORDER BY "latest_projection_updated_at" ASC NULLS LAST LIMIT 4' in sql


async def test_overview_latency_cursor_view_freshness_past_a_full_window_is_queried() -> (
    None
):
    """A full walk window holds the oldest keys, so it cannot name the newest."""
    clock = _Clock()
    database = _Database(clock, _DAILY)
    database.newest = _NEWEST
    database.rows_served = 4
    source = _source(clock, database)
    cfg = _cursor_cfg()
    await source.rows(
        cfg, order_spec=cfg.order_by_spec, tenant_id=_TENANT, selection="walk"
    )

    assert await source.latest_event_at(cfg, tenant_id=_TENANT) == _NEWEST
    assert database.evaluations == 2
