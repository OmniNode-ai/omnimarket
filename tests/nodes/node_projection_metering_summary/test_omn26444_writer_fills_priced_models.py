# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26444 (FILL-26444): the shared metering refresh fills savings_priced_models
from the pricing manifest through the writer's own adapter, with no tenant,
before it reads any run, so the shared savings view and the refresh read one
manifest. A failed fill is logged and the refresh still folds and stores
the same rows, as on the fold path, so a fill failure never stalls the
metering summary (review of omnimarket#6629, 2026-12-13).

The fold path (_project) also fills savings_priced_models before it folds any
run, and a failed fill there is caught and logged without breaking the fold
(F1, F2) and without changing a row the fold stores (F3). A fold that carries
no run reads none, so it sends no fill: test_writer.py holds that line."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import patch

import pytest

from omnimarket.handlers.savings_priced_models_fill import (
    refresh_shared_priced_models as _refresh_shared_priced_models,
)
from omnimarket.models.model_local_install_schema import local_priced_models_rows
from omnimarket.models.model_metering_summary_refresh_requested import (
    ModelMeteringSummaryRefreshRequested,
)
from omnimarket.nodes.node_projection_metering_summary import (
    ModelMeteringSummaryFoldRequest,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_store_refresh import (
    RECORDS_SQL,
    VISIBLE_TENANTS_SQL,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_projection_metering_summary import (
    HandlerProjectionMeteringSummary,
)
from omnimarket.nodes.node_projection_metering_summary.models import (
    ModelMeteringRecord,
    ModelMeteringSummaryFoldResult,
)

_TENANT = "a6666666-6666-4666-8666-666666666666"


async def _run_blocking(fn, *args):
    return fn(*args)


class FakeStore:
    def __init__(self, *, fail_fill: bool = False) -> None:
        self.statements: list[tuple[str, tuple[Any, ...], str | None]] = []
        self.fail_fill = fail_fill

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
        self.statements.append((sql, params, tenant))
        if "savings_priced_models" in sql:
            if self.fail_fill:
                raise RuntimeError("fill failed")
            return []
        if sql == VISIBLE_TENANTS_SQL:
            return [{"tenant_id": _TENANT}]
        if sql == RECORDS_SQL:
            return []
        if sql.startswith("SELECT pricing_manifest_version"):
            return []
        if sql.startswith("INSERT INTO public.metering_summary"):
            return [{"tenant_id": tenant}]
        raise AssertionError(f"unexpected statement: {sql}")


def _writer(store: FakeStore) -> MeteringSummaryProjectionWriter:
    writer = MeteringSummaryProjectionWriter.__new__(MeteringSummaryProjectionWriter)
    writer._db = cast(Any, store)
    writer._standalone_bindings = None
    writer._coalescer = None
    writer._clock = None
    writer._run_blocking = _run_blocking
    return writer


def _request() -> ModelMeteringSummaryRefreshRequested:
    return ModelMeteringSummaryRefreshRequested.model_validate(
        {
            "refresh_id": "metering-summary-refresh-20261123T030000Z",
            "reason": "schedule",
            "tenant_ids": None,
            "days": None,
            "requested_at": "2026-11-23T03:00:00Z",
        }
    )


def _fills(store: FakeStore) -> list[tuple[str, tuple[Any, ...], str | None]]:
    return [s for s in store.statements if "savings_priced_models" in s[0]]


def test_the_refresh_fills_the_priced_models_once_with_no_tenant() -> None:
    store = FakeStore()
    writer = _writer(store)
    asyncio.run(writer._refresh(_request()))
    fills = _fills(store)
    assert len(fills) == 1
    sql, params, tenant = fills[0]
    assert tenant is None
    assert "tenant_id" not in sql
    rows = local_priced_models_rows()
    assert list(params[0]) == [key for key, _ in rows]
    assert list(params[1]) == [bool(free) for _, free in rows]
    assert rows, "positive control: the manifest names at least one model"


def test_the_fill_runs_before_any_run_is_read() -> None:
    store = FakeStore()
    writer = _writer(store)
    asyncio.run(writer._refresh(_request()))
    first_fill = next(
        i for i, s in enumerate(store.statements) if "savings_priced_models" in s[0]
    )
    first_records = next(
        i
        for i, s in enumerate(store.statements)
        if s[0] in (RECORDS_SQL, VISIBLE_TENANTS_SQL)
    )
    assert first_fill < first_records


def test_a_failed_fill_is_logged_and_the_refresh_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A fill failure in _refresh is logged; the refresh still reads and folds."""
    store = FakeStore(fail_fill=True)
    writer = _writer(store)
    with caplog.at_level(logging.ERROR):
        result = asyncio.run(writer._refresh(_request()))
    assert _fills(store), "positive control: the refresh tried the fill"
    assert result["refresh_coalesced"] is False
    assert any(s[0] == VISIBLE_TENANTS_SQL for s in store.statements), (
        "the refresh must go on to read runs after a failed fill"
    )
    assert any(
        "refresh_shared_priced_models failed" in r.message for r in caplog.records
    ), "the fill failure must be logged"


def test_a_failed_fill_leaves_the_refresh_statements_unchanged() -> None:
    """The refresh sends the same non-fill statements whether the fill works or not."""

    def run(fail_fill: bool) -> FakeStore:
        store = FakeStore(fail_fill=fail_fill)
        asyncio.run(_writer(store)._refresh(_request()))
        return store

    def rest(store: FakeStore) -> list[tuple[str, tuple[Any, ...], str | None]]:
        return [s for s in store.statements if "savings_priced_models" not in s[0]]

    filled, failed = run(False), run(True)
    assert rest(filled), "positive control: the refresh read runs"
    assert rest(failed) == rest(filled)


_EMPTY_FOLD_RESULT = ModelMeteringSummaryFoldResult(rows=())


def _fold_request() -> ModelMeteringSummaryFoldRequest:
    """A fold that carries one run, so the fold path fills before folding it."""
    return ModelMeteringSummaryFoldRequest(
        tenant_id=_TENANT,
        records=(
            ModelMeteringRecord(
                correlation_id="run-1",
                occurred_at=datetime(2026, 10, 31, 12, tzinfo=UTC),
                tokens_in=1000,
                tokens_out=100,
            ),
        ),
        baseline_model="gpt-4o",
        as_of=datetime(2026, 11, 1, tzinfo=UTC),
    )


def test_the_fold_path_fills_priced_models() -> None:
    """F1: _project calls refresh_shared_priced_models before folding."""
    store = FakeStore()
    writer = _writer(store)
    call_order = []

    async def refresh(*args, **kwargs):
        call_order.append("refresh")
        return await _refresh_shared_priced_models(*args, **kwargs)

    def handle(*args, **kwargs):
        call_order.append("handle")
        return _EMPTY_FOLD_RESULT

    with (
        patch.object(HandlerProjectionMeteringSummary, "handle", side_effect=handle),
        patch(
            "omnimarket.nodes.node_projection_metering_summary.handlers"
            ".handler_metering_summary_writer.refresh_shared_priced_models",
            side_effect=refresh,
        ),
    ):
        asyncio.run(writer._project(_fold_request()))
    assert call_order == ["refresh", "handle"]
    fills = _fills(store)
    assert len(fills) == 1, f"expected one fill call, got {len(fills)}"
    _, _, tenant = fills[0]
    assert tenant is None, "the fill must carry no tenant"


def test_a_failed_fold_fill_logs_and_completes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F2: a fill failure in _project is caught, logged, and the fold still completes."""
    store = FakeStore(fail_fill=True)
    writer = _writer(store)
    with (
        caplog.at_level(logging.ERROR),
        patch.object(
            HandlerProjectionMeteringSummary, "handle", return_value=_EMPTY_FOLD_RESULT
        ),
    ):
        result = asyncio.run(writer._project(_fold_request()))
    assert "rows_upserted" in result, "fold must complete"
    assert result["tenant_id"] == _TENANT
    assert any(
        "refresh_shared_priced_models failed" in r.message for r in caplog.records
    ), "the fill failure must be logged"


def test_a_failed_fold_fill_leaves_the_stored_rows_unchanged() -> None:
    """F3: the same fold stores the same rows whether the fill succeeds or fails."""

    def run(fail_fill: bool) -> tuple[dict[str, Any], FakeStore]:
        store = FakeStore(fail_fill=fail_fill)
        return asyncio.run(_writer(store)._project(_fold_request())), store

    filled, filled_store = run(False)
    failed, failed_store = run(True)

    def stored(store: FakeStore) -> list[tuple[str, tuple[Any, ...], str | None]]:
        return [s for s in store.statements if "savings_priced_models" not in s[0]]

    assert _fills(filled_store), "the succeeding fold tried the fill"
    assert _fills(failed_store), "the failing fold tried the fill"
    assert stored(filled_store), "positive control: the fold stored rows"
    assert stored(failed_store) == stored(filled_store)
    assert failed["rows_upserted"] == filled["rows_upserted"] > 0
