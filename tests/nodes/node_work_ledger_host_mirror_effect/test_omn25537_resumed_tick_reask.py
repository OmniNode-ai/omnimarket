# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A timed-out read on a resumed mirror is asked again in the same tick, so a row still arrives in 300 s (OMN-25537).

Recorded from the unit journals of four lab hosts, 24 h to 2026-12-23T23:02Z: 33 to 38 of about 750 ticks
per host failed, about 30 of them alone, mostly a read not answered inside the read command's 60 s bound (about 63 s of
wall time). The declaration left a refused read to the next timer tick, 120 s later, so a row written just after a good
tick reached the host about 245 s later, plus the 60 s projection lag: over the 300 s bound.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers import (
    handler_work_ledger_host_mirror as handler_module,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_work_ledger_host_mirror import (
    EnumHostMirrorStatus,
    ModelHostMirrorRequest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadTimeoutError,
    ModelLedgerRow,
    ModelLedgerRowsPage,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_work_ledger_host_mirror_effect/contract.yaml"
)
# The recorded readings.
TIMED_OUT_READ_SECONDS = 63.0
ANSWERED_READ_SECONDS = 5.0
WRITTEN = datetime(2026, 12, 23, 19, 37, 34, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds


class TimedReader:
    """Answers or times out on a script of (seconds taken, row or None for a timeout)."""

    def __init__(
        self, clock: Clock, script: list[tuple[float, ModelLedgerRow | None]]
    ) -> None:
        self.clock = clock
        self.script = script
        self.bounds: list[float | None] = []

    def read_rows(
        self,
        *,
        since: datetime,
        cursor: str | None,
        page_size: int,
        timeout_seconds: float | None = None,
        arrived_since: datetime | None = None,
    ) -> ModelLedgerRowsPage:
        seconds, row = self.script.pop(0)
        self.bounds.append(timeout_seconds)
        self.clock.seconds += seconds
        if row is None:
            raise LedgerReadTimeoutError("Work-ledger read refused (TimeoutError)")
        return ModelLedgerRowsPage(
            rows=(row,), next_cursor=None, record_newest_row_ts=row.row_ts
        )


def _row(row_id: str, at: datetime) -> ModelLedgerRow:
    return ModelLedgerRow(
        row_id=row_id, row_ts=at, raw_row=f"{at:%Y-%m-%dT%H:%M:%SZ} | MSG | {row_id}"
    )


def _resumed_tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: list[tuple[float, ModelLedgerRow | None]],
) -> tuple[EnumHostMirrorStatus, TimedReader, float]:
    """One good tick that leaves a watermark, then the tick under test on ``script``."""
    clock = Clock()
    monkeypatch.setattr(handler_module.time, "monotonic", clock.monotonic)
    request = ModelHostMirrorRequest(
        mirror_path=tmp_path / "mirror.md",
        state_path=tmp_path / "state.json",
        now=WRITTEN,
    )
    first = _row("first", WRITTEN - timedelta(seconds=5))
    handler_module.HandlerWorkLedgerHostMirror(
        TimedReader(clock, [(ANSWERED_READ_SECONDS, first)])
    ).handle(request)
    reader = TimedReader(clock, script)
    started = clock.seconds
    result = handler_module.HandlerWorkLedgerHostMirror(reader).handle(request)
    return result.status, reader, clock.seconds - started


def test_the_recorded_timed_out_tick_still_delivers_the_row_inside_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["delivery"]

    status, reader, elapsed = _resumed_tick(
        tmp_path,
        monkeypatch,
        [
            (TIMED_OUT_READ_SECONDS, None),
            (ANSWERED_READ_SECONDS, _row("ruling", WRITTEN)),
        ],
    )

    assert status is EnumHostMirrorStatus.MIRRORED
    assert "| MSG | ruling" in (tmp_path / "mirror.md").read_text(encoding="utf-8")
    # Written just after the good tick's read: one timer period, this tick, then the projection lag.
    arrival = (
        delivery["tick_period_seconds"] + elapsed + delivery["projection_lag_seconds"]
    )
    assert arrival <= delivery["max_seconds"]
    # The second read is bounded by what is left of the declared budget, so it cannot outlive the unit's run limit.
    assert reader.bounds[0] is None
    assert reader.bounds[1] == pytest.approx(
        delivery["resume_reread_budget_seconds"] - TIMED_OUT_READ_SECONDS
    )


def test_a_resumed_tick_asks_at_most_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, reader, _ = _resumed_tick(
        tmp_path, monkeypatch, [(5.0, None), (5.0, None), (5.0, None)]
    )

    assert status is EnumHostMirrorStatus.REFUSED
    assert len(reader.bounds) == 2


def test_a_resumed_tick_with_no_time_left_leaves_the_read_to_the_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, reader, _ = _resumed_tick(
        tmp_path, monkeypatch, [(85.0, None), (5.0, None)]
    )

    assert status is EnumHostMirrorStatus.REFUSED
    assert len(reader.bounds) == 1


def test_the_declared_budget_fits_the_unit_run_limit() -> None:
    delivery = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["delivery"]
    budget = delivery["resume_reread_budget_seconds"]

    assert (
        budget
        == ModelHostMirrorRequest.model_fields["resume_reread_budget_seconds"].default
    )
    assert (
        budget
        <= delivery["tick_run_seconds"] - delivery["tick_start_allowance_seconds"]
    )
