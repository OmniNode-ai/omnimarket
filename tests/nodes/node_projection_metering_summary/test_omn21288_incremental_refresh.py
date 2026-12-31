# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21288: a metering refresh costs O(new runs) and never holds the loop.

On the dev runtime every delegation terminal refolded all 139,891 stored runs of
the dashboard tenant inside the one runtime process (3 to 8 s CPU each, 57 in 40
minutes), and /health stalled with it. These tests pin the two properties the
fix owes, with no wall-clock assertion on the work itself:

* cost: the work of one refresh after one new run is the same whatever the
  tenant has stored (counted in records folded and records read, never seconds);
* loop: while a refresh over a large store runs, a coroutine on the same loop
  keeps ticking (the CPU time in its largest gap is bounded by a constant);

and the equality the incremental path owes the full rebuild: the rows an
incremental history leaves are the rows a rebuild on demand writes.

They run against an in-memory fake store and do not claim live Postgres
validation.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple, cast

import pytest

from omnimarket.adapters.asyncpg_adapter import _refuse_unbound_tenant_scoped_write
from omnimarket.handlers.routing.byok_provider_backends import load_byok_plan_catalog
from omnimarket.models.model_metering_summary_refresh_requested import (
    EnumMeteringRefreshReason,
    ModelMeteringSummaryRefreshRequested,
)
from omnimarket.nodes.node_metering_summary_compute import (
    METERING_CAUSE_COLUMN,
    METERING_COLUMNS,
    HandlerMeteringSummary,
    ModelMeteringSummaryRequest,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)

pytestmark = pytest.mark.unit

_DEV = "820272f9-4aaf-5add-a2df-0af942852ab2"
_T0 = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)

# The cost bound: a refresh after ONE new run folds this many records at most
# (the all window and the new run's day window each see that one record), and
# the work at 4N stored runs may exceed the work at N by at most the same
# constant. Neither is a duration.
_MAX_RECORDS_FOLDED_PER_NEW_RUN = 2
_MAX_RECORDS_READ_PER_NEW_RUN = 1
_MAX_GROWTH_WITH_STORED_RUNS = 0
_SMALL_STORE_RUNS = 400
_STORE_GROWTH_FACTOR = 4

# The loop bound: a coroutine that yields on every turn must see the loop come
# back within this many seconds of CPU time while a refresh over _LARGE_STORE_RUNS
# runs. CPU time, so what other processes do on the machine is not in it. A loop
# that waits without using CPU, as in a blocking network call, is not seen either.
# The synchronous fold of that fixture holds the loop for well over a second.
_MAX_LOOP_GAP_SECONDS = 0.5
_LARGE_STORE_RUNS = 40_000
_MIN_TICKS_DURING_REFRESH = 20


def _run(
    n: int,
    at: datetime,
    *,
    model: str = "fixture-model-a",
    tokens: int = 100,
    cause: str | None = None,
) -> dict[str, Any]:
    # The shape asyncpg returns: TIMESTAMPTZ as datetime, NUMERIC as Decimal. The
    # keys are the producer's own column list, so a column the reader adds or
    # drops breaks this fixture instead of leaving it green.
    row = dict(
        zip(
            METERING_COLUMNS,
            (
                f"run-{n:07d}",
                at,
                model,
                model,
                "document",
                tokens,
                tokens // 2,
                Decimal("0.0001"),
                Decimal("0.01"),
            ),
            strict=True,
        )
    )
    row[METERING_CAUSE_COLUMN] = cause
    return row


def _runs(count: int, *, start: int = 0, per_day: int = 40) -> list[dict[str, Any]]:
    models = ("fixture-model-a", "fixture-model-b", "inkling-2-mini")
    return [
        _run(
            start + i,
            _T0 + timedelta(days=(start + i) // per_day, seconds=(start + i) % per_day),
            model=models[i % len(models)],
            tokens=0 if i % 17 == 0 else 100 + i % 50,
            cause="refused" if i % 23 == 0 else None,
        )
        for i in range(count)
    ]


class FakeStore:
    """Answers the refresh's reads by statement shape and keeps the upserted rows.

    The store is told apart by what a statement reads and with which parameters,
    never by an imported SQL constant, so the same fake drives the refresh before
    and after the change.
    """

    def __init__(self, runs: list[dict[str, Any]]) -> None:
        self.runs = runs
        self.rows: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.pairs: dict[tuple[str, str], bool] = {}
        self.records_read = 0
        self.full_reads = 0
        self.incremental_reads = 0

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute_in_transaction(
        self, queries: list[tuple[str, tuple[Any, ...]]], *, tenant: str | None = None
    ) -> None:
        for query, params in queries:
            await self.execute(query, *params, tenant=tenant)

    async def execute(
        self, sql: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        if "DISTINCT tenant_id" in sql:
            return [{"tenant_id": _DEV}]
        if "savings_priced_byok_pairs" in sql or "DISTINCT delegated_to" in sql:
            return self._byok_pairs(sql, params, tenant)
        if "FROM public.delegation_events" in sql:
            assert tenant == params[0], "a tenant read runs under its own tenant"
            if len(params) == 1:
                self.full_reads += 1
                out = list(self.runs)
            else:
                # (tenant, watermark): the runs created at or after the watermark.
                self.incremental_reads += 1
                out = [r for r in self.runs if r["created_at"] >= params[1]]
            self.records_read += len(out)
            return out
        if "FROM public.metering_summary" in sql:
            tenant_id, baseline = str(params[0]), str(params[1])
            if len(params) == 2:
                row = self.rows.get((tenant_id, "all", "", baseline))
                return [] if row is None else [row]
            days = {str(d) for d in params[2]}
            return [
                row
                for (t, kind, start, base), row in sorted(self.rows.items())
                if t == tenant_id
                and base == baseline
                and kind == "day"
                and start in days
            ]
        if sql.startswith("INSERT INTO public.metering_summary"):
            _refuse_unbound_tenant_scoped_write(sql, tenant)
            columns = sql[sql.index("(") + 1 : sql.index(")")].split(", ")
            row = dict(zip(columns, params, strict=True))
            assert tenant == row["tenant_id"]
            key = (
                row["tenant_id"],
                row["window_kind"],
                row["window_start"],
                row["baseline_model"],
            )
            self.rows[key] = row
            return [{"tenant_id": row["tenant_id"]}]
        if "public.savings_priced_models" in sql:
            # OMN-26444: each refresh refills the priced models first, with no
            # tenant; the real adapter's refusal still applies.
            _refuse_unbound_tenant_scoped_write(sql, tenant)
            return []
        raise AssertionError(f"unexpected statement: {sql}")

    def _byok_pairs(
        self, sql: str, params: tuple[Any, ...], tenant: str | None
    ) -> list[dict[str, Any]]:
        """OMN-27499: the BYOK pair fill, which each refresh runs before it folds.

        ``records_read`` counts the runs read to be folded, so the pairs the fill
        reads are not in it.
        """
        if "INSERT INTO public.savings_priced_byok_pairs" in sql:
            _refuse_unbound_tenant_scoped_write(sql, tenant)
            backends, models, frees, gone_backends, gone_models = params
            self.pairs.update(
                zip(zip(backends, models, strict=True), frees, strict=True)
            )
            for gone in zip(gone_backends, gone_models, strict=True):
                self.pairs.pop(gone, None)
            return []
        if "DISTINCT delegated_to" in sql:
            backends, tenant_id = params
            assert tenant == tenant_id, "a tenant read runs under its own tenant"
            # A set: this scan stands for the database's and runs on the loop.
            wanted = set(backends)
            named = {
                (r["delegated_to"], r["model_name"] or r["delegated_to"])
                for r in self.runs
                if r["delegated_to"].strip() in wanted
            }
            return [{"backend_id": b, "model_key": m} for b, m in named]
        if sql.startswith("SELECT backend_id, model_key, free FROM"):
            return [
                {"backend_id": b, "model_key": m, "free": free}
                for (b, m), free in self.pairs.items()
            ]
        raise AssertionError(f"unexpected statement: {sql}")


def _writer(store: FakeStore) -> MeteringSummaryProjectionWriter:
    writer = MeteringSummaryProjectionWriter.__new__(MeteringSummaryProjectionWriter)
    writer._db = cast(Any, store)
    writer._standalone_bindings = None
    writer._coalescer = None
    writer._clock = None
    return writer


def _request(
    reason: EnumMeteringRefreshReason, days: list[date] | None = None, n: int = 0
) -> ModelMeteringSummaryRefreshRequested:
    return ModelMeteringSummaryRefreshRequested(
        refresh_id=f"omn21288-{reason.value}-{n}",
        reason=reason,
        tenant_ids=(_DEV,),
        days=None if days is None else frozenset(days),
        requested_at=datetime(2026, 11, 24, 19, 0, tzinfo=UTC),
    )


def _terminal(store: FakeStore, run: dict[str, Any], n: int) -> dict[str, Any]:
    store.runs.append(run)
    day = run["created_at"].date()
    return asyncio.run(
        _writer(store)._refresh(
            _request(EnumMeteringRefreshReason.DELEGATION_TERMINAL, [day], n)
        )
    )


def _bootstrap(store: FakeStore) -> None:
    """The first refresh of a tenant has nothing to continue from: it folds whole."""
    asyncio.run(_writer(store)._refresh(_request(EnumMeteringRefreshReason.SCHEDULE)))


@pytest.fixture(autouse=True)
def _no_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)


@pytest.fixture(autouse=True)
def _every_fill_works(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """A failed fill is logged as an error, a failed read of a tenant's pairs as a
    warning, and the refresh goes on, so a statement the fake refuses would leave
    these tests green on the failed path alone."""
    yield
    logged = caplog.get_records("call")
    assert [r.getMessage() for r in logged if r.levelno >= logging.WARNING] == []


@pytest.fixture
def folded_records(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The record count of every fold the canonical summary handler is asked for."""
    counts: list[int] = []
    real = HandlerMeteringSummary.handle

    def counting(
        self: HandlerMeteringSummary, payload: ModelMeteringSummaryRequest
    ) -> Any:
        counts.append(len(payload.records))
        return real(self, payload)

    monkeypatch.setattr(HandlerMeteringSummary, "handle", counting)
    return counts


def _work_of_one_terminal(stored: int, folded: list[int]) -> tuple[int, int]:
    store = FakeStore(_runs(stored))
    _bootstrap(store)
    folded.clear()
    store.records_read = 0
    newest = max(r["created_at"] for r in store.runs)
    result = _terminal(store, _run(stored, newest + timedelta(seconds=30)), n=stored)
    assert result["rows_upserted"] > 0, "the terminal's rows are stored"
    return sum(folded), store.records_read


def test_cost_of_a_terminal_refresh_does_not_grow_with_stored_runs(
    folded_records: list[int],
) -> None:
    small_folded, small_read = _work_of_one_terminal(_SMALL_STORE_RUNS, folded_records)
    large_folded, large_read = _work_of_one_terminal(
        _SMALL_STORE_RUNS * _STORE_GROWTH_FACTOR, folded_records
    )

    assert small_folded <= _MAX_RECORDS_FOLDED_PER_NEW_RUN
    assert large_folded <= _MAX_RECORDS_FOLDED_PER_NEW_RUN
    assert large_folded - small_folded <= _MAX_GROWTH_WITH_STORED_RUNS
    assert small_read <= _MAX_RECORDS_READ_PER_NEW_RUN
    assert large_read - small_read <= _MAX_GROWTH_WITH_STORED_RUNS


def test_a_terminal_refresh_never_reads_the_whole_store_once_state_exists() -> None:
    store = FakeStore(_runs(_SMALL_STORE_RUNS))
    _bootstrap(store)
    assert store.full_reads == 1, "the first refresh has no state: it folds whole"
    newest = max(r["created_at"] for r in store.runs)
    for i in range(3):
        _terminal(store, _run(9000 + i, newest + timedelta(minutes=i + 1)), n=i)
    assert store.full_reads == 1
    assert store.incremental_reads == 3


def test_a_refresh_stores_the_price_of_a_byok_run() -> None:
    """The one run here on a customer's own key, so the fill has a pair to store."""
    backend, model = next(
        (plan.backend_id, price.model_name)
        for plan in load_byok_plan_catalog().values()
        for price in plan.model_prices
        if price.input_per_1m_usd > 0
    )
    byok_run = {**_run(10, _T0, model=model), "delegated_to": backend}
    store = FakeStore([*_runs(10), byok_run])
    _bootstrap(store)
    assert store.pairs == {(backend, model): False}


def _stored_rows(store: FakeStore) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    """Every stored row, with a day row's as_of left out.

    A day row's as_of is when that day was last folded; a rebuild folds every day
    at once and an incremental history folds a day only when a run lands in it,
    so the two differ there by design. Every other column, and the all row's
    as_of (the watermark), must be equal.
    """
    return {
        key: {c: v for c, v in row.items() if not (key[1] == "day" and c == "as_of")}
        for key, row in store.rows.items()
    }


def test_incremental_history_equals_a_full_rebuild_on_demand() -> None:
    first = _runs(300)
    store = FakeStore(list(first))
    _bootstrap(store)

    newest = max(r["created_at"] for r in store.runs)
    later = [
        _run(
            1000 + i,
            newest + timedelta(hours=i * 7, seconds=i),
            model=("fixture-model-b", "inkling-2-mini", "fixture-model-a")[i % 3],
            tokens=0 if i % 5 == 0 else 80 + i,
            cause="timeout" if i % 4 == 0 else None,
        )
        for i in range(1, 40)
    ]
    for i, run in enumerate(later):
        _terminal(store, run, n=i)
    incremental = _stored_rows(store)
    assert store.full_reads == 1

    # The same runs, folded whole by a fresh store's first refresh.
    fresh = FakeStore(list(store.runs))
    _bootstrap(fresh)
    assert incremental == _stored_rows(fresh)

    # And the rebuild on demand, asked of the incremental store itself.
    asyncio.run(
        _writer(store)._refresh(_request(EnumMeteringRefreshReason.BACKFILL, n=99))
    )
    assert store.full_reads == 2
    assert incremental == _stored_rows(store)


def test_a_rebuild_on_demand_picks_up_a_run_older_than_the_watermark() -> None:
    store = FakeStore(_runs(120))
    _bootstrap(store)
    newest = max(r["created_at"] for r in store.runs)
    _terminal(store, _run(5000, newest + timedelta(minutes=5)), n=1)

    # A late run: created before the stored watermark, so the incremental path
    # (which continues from the watermark) does not see it; the rebuild does.
    store.runs.append(_run(5001, _T0 + timedelta(hours=1)))
    _terminal(store, _run(5002, newest + timedelta(minutes=9)), n=2)
    incremental_total = store.rows[(_DEV, "all", "", _baseline(store))]["runs_total"]
    assert incremental_total == len(store.runs) - 1

    asyncio.run(
        _writer(store)._refresh(_request(EnumMeteringRefreshReason.BACKFILL, n=3))
    )
    assert store.rows[(_DEV, "all", "", _baseline(store))]["runs_total"] == len(
        store.runs
    )


def _baseline(store: FakeStore) -> str:
    return next(key[3] for key in store.rows if key[1] == "all")


_GAP_ROUNDS = 3


class _Gap(NamedTuple):
    """The most CPU time spent between two turns of a yielding coroutine, in seconds.

    ``loop_thread`` is the loop thread's own. ``process`` adds the worker threads: one
    that keeps the interpreter lock stops the loop and uses no CPU time of its thread.
    """

    loop_thread: float
    process: float


async def _longest_gap(work: Awaitable[Any]) -> tuple[_Gap, int, Any]:
    """The longest gap a yielding coroutine sees while ``work`` runs on the loop."""
    stop = asyncio.Event()
    gaps: list[_Gap] = []

    async def ticker() -> None:
        last = _Gap(time.thread_time(), time.process_time())
        while not stop.is_set():
            await asyncio.sleep(0)
            now = _Gap(time.thread_time(), time.process_time())
            gaps.append(
                _Gap(now.loop_thread - last.loop_thread, now.process - last.process)
            )
            last = now

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    try:
        result = await work
    finally:
        stop.set()
        await tick
    longest = _Gap(max(g.loop_thread for g in gaps), max(g.process for g in gaps))
    return longest, len(gaps), result


async def _quietest_gap(
    make_work: Callable[[], Awaitable[Any]], rounds: int = _GAP_ROUNDS
) -> tuple[_Gap, int, Any]:
    """The smallest longest-gap over up to ``rounds`` runs of the same work.

    ``make_work`` prepares a round before its clock starts. Code that holds the loop
    holds it the same way in every run, so its gap is the floor of every round. CPU
    time leaves out what other processes do; a virtual machine may still book a pause
    of its host as CPU time, in one round only, so the first clean round settles it.
    """
    best: tuple[_Gap, int, Any] | None = None
    for _ in range(rounds):
        measured = await _longest_gap(make_work())
        if best is None or max(measured[0]) < max(best[0]):
            best = measured
        if max(measured[0]) < _MAX_LOOP_GAP_SECONDS:
            break
    assert best is not None
    return best


def _large_refresh(*, inline_fold: bool = False) -> Callable[[], Awaitable[Any]]:
    def make_work() -> Awaitable[Any]:
        writer = _writer(FakeStore(_runs(_LARGE_STORE_RUNS, per_day=2000)))
        if inline_fold:

            async def on_the_loop(fn: Callable[..., Any], *args: Any) -> Any:
                return fn(*args)

            writer._run_blocking = on_the_loop
        return writer._refresh(_request(EnumMeteringRefreshReason.SCHEDULE))

    return make_work


def test_the_refresh_does_not_hold_the_loop_over_a_large_store() -> None:
    # Steady state: the writer has already read its contract once (a one-time
    # parse that is not what a refresh costs), so warm it on a small store.
    _bootstrap(FakeStore(_runs(10)))
    max_gap, ticks, result = asyncio.run(_quietest_gap(_large_refresh()))
    assert result["rows_upserted"] > 0
    assert max_gap.loop_thread < _MAX_LOOP_GAP_SECONDS
    assert max_gap.process < _MAX_LOOP_GAP_SECONDS, "a worker kept the interpreter lock"
    assert ticks >= _MIN_TICKS_DURING_REFRESH


def test_a_fold_made_synchronous_on_the_loop_is_read_as_a_hold() -> None:
    """Control: the same refresh with its fold run on the loop fails every round."""
    _bootstrap(FakeStore(_runs(10)))
    max_gap, _, result = asyncio.run(_quietest_gap(_large_refresh(inline_fold=True)))
    assert result["rows_upserted"] > 0
    assert max_gap.loop_thread >= _MAX_LOOP_GAP_SECONDS


def test_time_the_loop_thread_does_not_run_is_not_read_as_a_hold() -> None:
    """Control: the machine runs something else for longer than the limit, in every round."""

    async def work() -> None:
        time.sleep(_MAX_LOOP_GAP_SECONDS * 1.5)

    max_gap, _, _ = asyncio.run(_longest_gap(work()))
    assert max(max_gap) < _MAX_LOOP_GAP_SECONDS


def test_a_one_off_runner_stall_is_not_read_as_a_hold() -> None:
    """Control: one round with a stall booked as CPU time, the work holding nothing, passes."""
    rounds: list[int] = []

    async def work() -> str:
        rounds.append(1)
        if len(rounds) == 1:
            stalled_until = time.thread_time() + _MAX_LOOP_GAP_SECONDS * 1.5
            while time.thread_time() < stalled_until:
                pass
        await asyncio.sleep(0)
        return "done"

    max_gap, _, _ = asyncio.run(_quietest_gap(work))
    assert len(rounds) == 2
    assert max(max_gap) < _MAX_LOOP_GAP_SECONDS
