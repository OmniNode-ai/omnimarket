# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The held windows of the work ledger query node never hold more rows than the bound (OMN-26609).

The held rows windows and the held whole-window reads were bounded by count and TTL only, so a few
large windows filled the member's memory limit and it was killed. One bound on the rows held across
both, and across every handler of the process, is declared in the contract. The rows held are counted
here from what the caches still answer, never from the bound's own counter.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerParityStatus,
    ModelWorkLedgerParity,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    handler_work_ledger_query as handler_module,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_read_cache import (
    HeldRead,
    ReadCache,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    ModelRowsWindowCacheSettings,
    RowsWindowCache,
    WindowSnapshot,
    load_rows_window_cache_settings,
)

pytestmark = pytest.mark.unit

UNTIL = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)
CONTRACT = Path(handler_module.__file__).parents[1] / "contract.yaml"
# the handler is only constructed here, never asked to read
_NO_READER = cast("handler_module.ProtocolWorkLedgerQueryReader", object())


def _record(i: int) -> ModelWorkLedgerRowRecord:
    ts = UNTIL - timedelta(days=1) + timedelta(seconds=i)
    line = f"{ts:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane=l | n={i}"
    return ModelWorkLedgerRowRecord(
        row_id=f"r{i}",
        row_ts=ts,
        row_type="STATUS",
        text=line,
        raw_row=line,
        source="live",
    )


def _snapshot(rows: int) -> WindowSnapshot:
    return WindowSnapshot(
        ordered=tuple(_record(i) for i in range(rows)),
        rows_read=rows,
        newest_row_ts=None,
        newest_projected_at=None,
        parity=ModelWorkLedgerParity(
            status=next(iter(EnumWorkLedgerParityStatus)), days=()
        ),
    )


def _held(rows: int) -> HeldRead:
    held = HeldRead.build(
        since=None,
        until=UNTIL,
        parsed=[],
        record_ts=[_record(i).row_ts for i in range(rows)],
        newest_row_ts=None,
        newest_projected_at=None,
    )
    assert held is not None
    return held


def _settings(max_held_rows: int) -> ModelRowsWindowCacheSettings:
    return ModelRowsWindowCacheSettings(
        ttl_seconds=600,
        max_windows=32,
        max_read_windows=16,
        max_held_rows=max_held_rows,
    )


def _caches(max_held_rows: int, now: list[float]) -> tuple[RowsWindowCache, ReadCache]:
    windows = RowsWindowCache(_settings(max_held_rows), clock=lambda: now[0])
    reads = ReadCache(windows.settings, windows.clock, held_rows=windows.held_rows)
    return windows, reads


def _rows_held(windows: RowsWindowCache, reads: ReadCache, keys: int) -> int:
    total = 0
    for i in range(keys):
        snapshot = windows.get((i,))
        held = reads.get((i,))
        total += len(snapshot.ordered) if snapshot is not None else 0
        total += len(held.record_ts) if held is not None else 0
    return total


def test_held_rows_bound_holds_across_many_large_windows_of_both_caches() -> None:
    now = [0.0]
    windows, reads = _caches(100, now)
    for i in range(40):
        now[0] += 1.0
        if i % 2:
            windows.put((i,), _snapshot(30))
        else:
            reads.put((i,), _held(30))
        assert _rows_held(windows, reads, i + 1) <= 100
    # positive control: the bound is used, not emptied
    assert _rows_held(windows, reads, 40) == 90


def test_held_rows_bound_evicts_the_oldest_window_first() -> None:
    now = [0.0]
    windows, reads = _caches(100, now)
    windows.put((0,), _snapshot(40))
    now[0] = 1.0
    reads.put((1,), _held(40))
    now[0] = 2.0
    windows.put((2,), _snapshot(40))
    assert windows.get((0,)) is None
    assert reads.get((1,)) is not None
    assert windows.get((2,)) is not None


def test_held_rows_bound_never_holds_a_window_larger_than_itself() -> None:
    now = [0.0]
    windows, reads = _caches(100, now)
    reads.put((0,), _held(60))
    windows.put((1,), _snapshot(101))
    reads.put((2,), _held(101))
    assert windows.get((1,)) is None
    assert reads.get((2,)) is None
    assert reads.get((0,)) is not None


def test_held_rows_bound_counts_a_replaced_window_once() -> None:
    now = [0.0]
    windows, reads = _caches(100, now)
    windows.put((0,), _snapshot(50))
    reads.put((1,), _held(40))
    now[0] = 1.0
    windows.put((0,), _snapshot(60))
    assert windows.get((0,)) is not None
    assert reads.get((1,)) is not None


def test_held_rows_bound_eviction_logs_the_rows_held(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = [0.0]
    windows, _ = _caches(100, now)
    windows.put((0,), _snapshot(70))
    with caplog.at_level(logging.INFO):
        now[0] = 1.0
        windows.put((1,), _snapshot(80))
    assert "rows=70 rows_held=0 bound=100" in caplog.text


def test_held_rows_bound_is_one_for_every_handler_of_the_process() -> None:
    first = handler_module.HandlerWorkLedgerQuery(reader=_NO_READER)
    second = handler_module.HandlerWorkLedgerQuery(reader=_NO_READER)
    assert first._held_windows.held_rows is second._held_windows.held_rows
    assert first._held_reads.held_rows is first._held_windows.held_rows


def test_held_rows_bound_is_declared_by_the_contract_and_overridden_by_overlay(
    tmp_path: Path,
) -> None:
    declared = yaml.safe_load(CONTRACT.read_text())["work_ledger_query"]
    bound = declared["rows_window_cache"]["max_held_rows"]
    assert load_rows_window_cache_settings(CONTRACT, {}).max_held_rows == bound
    # a window the store may return for one read (rows_read_bound) can always be held
    assert bound >= declared["rows_read_bound"]
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nrows_window_cache_max_held_rows: 77\n"
    )
    environ = {"ONEX_LEDGER_QUERY_OVERLAY": str(overlay)}
    assert load_rows_window_cache_settings(CONTRACT, environ).max_held_rows == 77
    assert handler_module.load_rows_window(CONTRACT, environ) == timedelta(days=3)
