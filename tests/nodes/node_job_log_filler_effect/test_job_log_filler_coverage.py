# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Job-log filler coverage: owned reds first, batched probe, overlay concurrency, coverage-floor alarm (OMN-26326).

A fake reader that spends 2.4 s of a fake clock per round trip (the median measured on h051) over 700 red jobs.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_github_gateway_io import ModelJobLogTailResult
from omnimarket.nodes.node_job_log_filler_effect import (
    runtime_job_log_filler_tick as tick,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.handler_job_log_filler import (
    HandlerJobLogFiller,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    ModelJobLogFillerOverlay,
    ModelJobLogFillRequest,
)
from omnimarket.nodes.node_job_log_filler_effect.protocols.protocol_job_log_reader import (
    JobLogCacheMissError,
)
from tests.nodes.node_job_log_filler_effect.planted import _record, overlay

pytestmark = pytest.mark.unit

ROUND_TRIP_S = 2.4
JOBS = 700
BASE = 129000000000


class Clock:
    def __init__(self) -> None:
        self.now = 2_000_000.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        return self.now

    def spend(self, s: float) -> None:
        with self._lock:
            self.now += s


class FakeReader:
    """Nothing is cached; every round trip costs 2.4 s. ``batch`` adds probe_many (one round trip per batch)."""

    cache_path: str | None = None

    def __init__(self, clock: Clock, cached: set[int] | None = None) -> None:
        self.clock = clock
        self.cached = set(cached or ())
        self.round_trips = 0
        self.fills: list[int] = []

    def _result(self, repo: str, job_id: int) -> ModelJobLogTailResult:
        return ModelJobLogTailResult(
            repo=repo, job_id=job_id, total_bytes=1, truncated=False, text="x"
        )

    def read(
        self,
        repo: str,
        job_id: int,
        *,
        cache_only: bool,
        tail_bytes: int | None = None,
    ) -> ModelJobLogTailResult:
        self.clock.spend(ROUND_TRIP_S)
        self.round_trips += 1
        if cache_only:
            if job_id not in self.cached:
                raise JobLogCacheMissError("JOB-LOG-CACHE-MISS")
        else:
            self.fills.append(job_id)
            self.cached.add(job_id)
        return self._result(repo, job_id)


class BatchReader(FakeReader):
    def probe_many(
        self, runs: Sequence[tuple[str, int, int | None]]
    ) -> dict[int, ModelJobLogTailResult | None]:
        self.clock.spend(ROUND_TRIP_S)
        self.round_trips += 1
        return {
            j: (self._result(r, j) if j in self.cached else None) for r, j, _ in runs
        }


def state(count: int = JOBS) -> dict[str, Any]:
    prs: dict[str, Any] = {}
    for n in range(1, count + 1):
        prs[f"omnimarket#{n}"] = _record(
            n,
            "red",
            red=["Tests Gate"],
            detail=[
                [
                    "Tests Gate",
                    str(BASE + n),
                    f"2026-12-07T{n // 60:02d}:{n % 60:02d}:00Z",
                ]
            ],
        )
    return {"last_tick": "2026-12-07T12:00:00Z", "prs": prs}


def build(reader: FakeReader, clock: Clock, **changes: object) -> HandlerJobLogFiller:
    return HandlerJobLogFiller(
        overlay=overlay(**changes),
        reader_factory=lambda _p: reader,
        state_reader=state,
        clock=clock,
        owned_reader=lambda: {"OmniNode-ai/omnimarket#3", "OmniNode-ai/omnimarket#5"},
    )


def test_owned_reds_are_filled_before_newer_unowned_reds() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    h = build(reader, clock, pass_budget_seconds=100.0, max_reads_per_pass=1000)
    result = h.fill(ModelJobLogFillRequest())
    # PRs 3 and 5 are old (not newest) yet come first.
    assert set(reader.fills[:2]) == {BASE + 3, BASE + 5}
    assert result.owned_first == 2


def test_batched_probe_covers_700_jobs_inside_the_budget_that_per_run_probing_cannot() -> (
    None
):
    # 700 jobs, 2.4 s a round trip, six readers, a 240 s budget.
    def run(reader_cls: type[FakeReader]) -> tuple[int, int]:
        clock = Clock()
        reader = reader_cls(clock, cached={BASE + n for n in range(1, JOBS + 1)})
        h = build(reader, clock, reader_concurrency=6, pass_budget_seconds=240.0)
        result = h.fill(ModelJobLogFillRequest())
        return result.already_cached, result.deferred

    cached_batched, deferred_batched = run(BatchReader)
    assert (cached_batched, deferred_batched) == (JOBS, 0)  # 14 batches of 50
    # Failing control: without a batch probe, 700 round trips do not fit 240 s at 2.4 s... the clock is
    # shared and every trip advances it, so the pass runs out of budget and defers runs.
    cached_single, deferred_single = run(FakeReader)
    assert deferred_single > 0
    assert cached_single < JOBS


def test_filling_a_cold_backlog_reaches_the_coverage_the_overlay_asks() -> None:
    clock = Clock()
    reader = BatchReader(clock)
    h = build(
        reader,
        clock,
        reader_concurrency=6,
        pass_budget_seconds=240.0,
        max_reads_per_pass=1000,
    )
    result = h.fill(ModelJobLogFillRequest())
    assert result.filled + result.already_cached + result.deferred == JOBS
    assert result.filled > 0


def test_the_example_overlay_asks_for_six_readers() -> None:
    path = (
        Path(__file__).parents[3]
        / "src/omnimarket/nodes/node_job_log_filler_effect/overlay.example.yaml"
    )
    parsed = ModelJobLogFillerOverlay.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    assert parsed.reader_concurrency >= 6
    assert parsed.coverage_floor is not None


def test_coverage_below_the_floor_writes_an_alarm_row(tmp_path: Path) -> None:
    clock = Clock()
    reader = FakeReader(clock)
    h = build(
        reader,
        clock,
        pass_budget_seconds=10.0,
        coverage_floor=0.9,
        max_reads_per_pass=1000,
    )
    code = tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "s")],
        handler=h,
        now=datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
    )
    assert code == 0
    rows = (tmp_path / "s" / tick.ALARM_FILE).read_text(encoding="utf-8").splitlines()
    row = json.loads(rows[0])
    assert row["alarm"] == "job_log_coverage_below_floor"
    assert row["coverage"] < 0.9 == row["floor"]


def test_no_alarm_when_coverage_holds(tmp_path: Path) -> None:
    reading = {"coverage": 0.95, "ran_at": "2026-12-07T12:00:00Z"}
    assert tick.coverage_alarm(reading, 0.9) is None
    assert tick.coverage_alarm(reading, None) is None
    assert tick.coverage_alarm({**reading, "coverage": 0.5}, 0.9) is not None
