# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474: a run whose row lands after its terminal's metering refresh is still counted.

Read on cloud dev 2026-12-21: run 175e6ba3's terminal refresh ran at 08:27:54.638 and
folded nothing, because the delegation writer stored the run at 08:27:55; the Overview
then read "30 runs" against "metering summary counts 29". The schedule refresh that
should have caught it up failed every 15 minutes: with no tenant named, the store's
tenant list is read under the lane's own tenant, and the dev row-level security
policy refused it (invalid input syntax for type uuid: "omninode", 3,528 log lines
from 2026-12-20T21:30Z). Failure modes:
  L1  the late run is never folded (the schedule refresh still raises);
  L2  the schedule refresh raises when the tenant list cannot be read;
  L3  a tenant is retried forever when its terminal refresh had nothing to fold;
  L4  a lane that can list its tenants loses the whole refresh it had;
  L5  a terminal refresh the coalescer holds back is never folded;
  L6  a database outage while listing tenants settles the refresh with nothing folded;
  L7  a tenant marked late again while a refresh runs is dropped by that refresh.
These drive the writer's runtime entry point with the store-refresh tests' fake store;
they do not claim live Postgres validation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_store_refresh import (
    VISIBLE_TENANTS_SQL,
)
from tests.nodes.node_projection_metering_summary.test_omn24492_writer_coalescing import (
    _DEV,
    FakeStore,
    _command,
    _run,
    _store_topic,
    _writer,
)

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)


class RlsRefusingStore(FakeStore):
    """The dev store: listing tenants under the lane's own tenant is refused."""

    async def execute_in_transaction(
        self, queries: list[tuple[str, tuple[Any, ...]]], *, tenant: str | None = None
    ) -> None:
        for query, params in queries:
            await self.execute(query, *params, tenant=tenant)

    async def execute(
        self, sql: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        if sql == VISIBLE_TENANTS_SQL:
            self.reads.append(("visible", tenant))
            raise ValueError('invalid input syntax for type uuid: "omninode"')
        return await super().execute(sql, *params, tenant=tenant)


def _send(writer: Any, **overrides: Any) -> dict[str, Any]:
    return writer.handle({**_command(**overrides), "_topic": _store_topic()})


def _terminal(writer: Any, run: str) -> dict[str, Any]:
    return _send(
        writer,
        reason="delegation_terminal",
        refresh_id=f"delegation-terminal-{run}",
        tenant_ids=[_DEV],
        days=["2026-12-21"],
    )


def _all_runs(store: FakeStore) -> int:
    rows = [
        row for (t, kind, _, _), row in store.rows.items() if (t, kind) == (_DEV, "all")
    ]
    assert len(rows) == 1
    import json

    return int(json.loads(rows[0]["summary_json"])["runs_total"])


def test_l1_a_run_stored_after_its_terminal_refresh_is_folded_by_the_next_schedule() -> (
    None
):
    first = _run("run-1", _T0)
    store = RlsRefusingStore({_DEV: [first]})
    writer = _writer(store)
    _terminal(writer, "run-1")
    assert _all_runs(store) == 1
    # Run 2's terminal refresh reads the store before the delegation writer stores run 2.
    assert _terminal(writer, "run-2")["tenants_unchanged"] == [_DEV]
    store.runs[_DEV].append(_run("run-2", _T0 + timedelta(minutes=5)))
    result = _send(writer, refresh_id="metering-summary-refresh-20261221T083000Z")
    assert result["tenants_refreshed"] == [_DEV]
    assert _all_runs(store) == 2


def test_l2_a_schedule_refresh_that_cannot_list_tenants_does_not_raise() -> None:
    store = RlsRefusingStore({_DEV: [_run("run-1", _T0)]})
    result = _send(
        _writer(store), refresh_id="metering-summary-refresh-20261221T083000Z"
    )
    assert result["tenants_refreshed"] == []
    assert ("visible", None) in store.reads


def test_l3_a_late_tenant_is_tried_at_one_schedule_refresh_only() -> None:
    store = RlsRefusingStore({_DEV: [_run("run-1", _T0)]})
    writer = _writer(store)
    _terminal(writer, "run-1")
    _terminal(writer, "run-2")  # never stored: a run that wrote no row
    _send(writer, refresh_id="metering-summary-refresh-20261221T083000Z")
    store.reads.clear()
    _send(writer, refresh_id="metering-summary-refresh-20261221T084500Z")
    assert [
        read for read in store.reads if read[0] not in ("visible", "priced_models")
    ] == []


def test_l4_a_lane_that_lists_its_tenants_keeps_the_whole_refresh() -> None:
    store = FakeStore({_DEV: [_run("run-1", _T0)]})
    result = _send(
        _writer(store), refresh_id="metering-summary-refresh-20261221T083000Z"
    )
    assert result["tenants_refreshed"] == [_DEV]
    assert _all_runs(store) == 1


def test_l5_a_held_back_terminal_refresh_is_folded_by_the_next_schedule() -> None:
    from omnimarket.nodes.node_projection_metering_summary.metering_refresh_coalescer import (
        MeteringRefreshCoalescer,
    )

    clock = [_T0 + timedelta(seconds=1)]
    store = RlsRefusingStore({_DEV: [_run("run-1", _T0)]})
    writer = _writer(
        store,
        coalescer=MeteringRefreshCoalescer(timedelta(seconds=300)),
        clock=lambda: clock[0],
    )
    _terminal(writer, "run-1")
    store.runs[_DEV].append(_run("run-2", _T0 + timedelta(seconds=30)))
    clock[0] = _T0 + timedelta(seconds=31)
    assert _terminal(writer, "run-2")["refresh_coalesced"] is True
    clock[0] = _T0 + timedelta(minutes=15)
    _send(writer, refresh_id="metering-summary-refresh-20261221T081500Z")
    assert _all_runs(store) == 2


def test_l6_a_database_outage_while_listing_tenants_still_fails_the_refresh() -> None:
    class DownStore(FakeStore):
        async def execute_in_transaction(
            self,
            queries: list[tuple[str, tuple[Any, ...]]],
            *,
            tenant: str | None = None,
        ) -> None:
            for query, params in queries:
                await self.execute(query, *params, tenant=tenant)

        async def execute(
            self, sql: str, *params: Any, tenant: str | None = None
        ) -> list[dict[str, Any]]:
            if sql == VISIBLE_TENANTS_SQL:
                raise ConnectionError("connection refused")
            return await super().execute(sql, *params, tenant=tenant)

    with pytest.raises(ConnectionError):
        _send(
            _writer(DownStore({_DEV: []})),
            refresh_id="metering-summary-refresh-20261221T083000Z",
        )


def test_l7_a_tenant_marked_again_during_a_refresh_stays_late() -> None:
    writer = _writer(FakeStore({}))
    writer._mark_late([_DEV])
    before = writer._late_snapshot()
    writer._mark_late([_DEV])  # another thread's terminal, while this refresh runs
    writer._settle_late(before, {_DEV})
    assert writer._late_snapshot() == {_DEV: 2}
