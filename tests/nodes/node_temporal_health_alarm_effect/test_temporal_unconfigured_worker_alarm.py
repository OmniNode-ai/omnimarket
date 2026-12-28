# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A worker unconfigured for more than one hour raises one alarm row (OMN-25981).

The supervisor retries a worker that exits 78 forever; before this nothing told anyone it had never been served.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_temporal_health_alarm_effect import (
    runtime_temporal_worker as worker,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_unconfigured_worker import (
    HandlerTemporalUnconfiguredWorker,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_unconfigured_worker import (
    ModelTemporalUnconfiguredWorkerRequest,
    ModelTemporalUnconfiguredWorkerResult,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
MODULE = "pkg.unset"


def _tick(
    handler: HandlerTemporalUnconfiguredWorker,
    state_dir: Path,
    after_s: float,
    *,
    serving: bool = False,
    module: str = MODULE,
) -> ModelTemporalUnconfiguredWorkerResult:
    return handler.handle(
        ModelTemporalUnconfiguredWorkerRequest(
            module=module,
            serving=serving,
            read_at=T0 + timedelta(seconds=after_s),
            host="lab",
            state_dir=state_dir,
        )
    )


@pytest.mark.unit
def test_one_hour_is_not_yet_an_alarm_and_past_it_appends_one_row(
    tmp_path: Path,
) -> None:
    rows: list[str] = []
    handler = HandlerTemporalUnconfiguredWorker(append=lambda r: rows.append(r) or "")
    for after in (0, 1800, 3600):
        assert _tick(handler, tmp_path, after).row_kind == "none"
    assert rows == []
    assert _tick(handler, tmp_path, 3601).outcome == "appended"
    assert _tick(handler, tmp_path, 4200).row_kind == "none"
    assert len(rows) == 1
    assert "src=alarm" in rows[0]
    assert "alarm=temporal-worker-unconfigured" in rows[0]
    assert f"module={MODULE}" in rows[0]
    assert "since=2026-01-01T12:00:00Z" in rows[0]


@pytest.mark.unit
def test_the_clock_survives_a_restart_of_the_unit(tmp_path: Path) -> None:
    rows: list[str] = []

    def append(row: str) -> str:
        rows.append(row)
        return ""

    _tick(HandlerTemporalUnconfiguredWorker(append=append), tmp_path, 0)
    _tick(HandlerTemporalUnconfiguredWorker(append=append), tmp_path, 3700)
    assert len(rows) == 1


@pytest.mark.unit
def test_a_row_that_was_not_appended_is_tried_again(tmp_path: Path) -> None:
    errors = ["bus down", ""]
    handler = HandlerTemporalUnconfiguredWorker(append=lambda _r: errors.pop(0))
    _tick(handler, tmp_path, 0)
    assert _tick(handler, tmp_path, 3700).outcome == "unappended"
    assert _tick(handler, tmp_path, 4300).outcome == "appended"


@pytest.mark.unit
def test_serving_after_an_alarm_appends_one_recovery_and_resets_the_clock(
    tmp_path: Path,
) -> None:
    rows: list[str] = []
    handler = HandlerTemporalUnconfiguredWorker(append=lambda r: rows.append(r) or "")
    _tick(handler, tmp_path, 0)
    _tick(handler, tmp_path, 3700)
    assert _tick(handler, tmp_path, 3800, serving=True).row_kind == "recovery"
    assert _tick(handler, tmp_path, 3900, serving=True).row_kind == "none"
    assert "state=recovered" in rows[-1]
    assert _tick(handler, tmp_path, 4000).row_kind == "none"
    assert len(rows) == 2


@pytest.mark.unit
def test_serving_before_an_alarm_writes_nothing_and_resets_the_clock(
    tmp_path: Path,
) -> None:
    rows: list[str] = []
    handler = HandlerTemporalUnconfiguredWorker(append=lambda r: rows.append(r) or "")
    _tick(handler, tmp_path, 0)
    _tick(handler, tmp_path, 100, serving=True)
    _tick(handler, tmp_path, 3700)
    assert rows == []


@pytest.mark.unit
def test_the_contract_declares_one_hour_as_the_bound() -> None:
    assert float(worker.worker_settings()["unconfigured_alarm_after_s"]) == 3600


@pytest.mark.unit
def test_the_supervisor_reports_each_unconfigured_exit_and_a_worker_that_is_served() -> (
    None
):
    seen: list[tuple[str, bool]] = []

    def report(module: str, serving: bool) -> bool:
        seen.append((module, serving))
        return True

    code = worker.supervise(
        [
            [sys.executable, "-c", "raise SystemExit(78)", "-m", "pkg.unset"],
            [
                sys.executable,
                "-c",
                "import time; time.sleep(2); raise SystemExit(4)",
                "-m",
                "pkg.up",
            ],
        ],
        {},
        poll_interval=0.05,
        grace=5.0,
        unconfigured_retry_s=600.0,
        served_after_s=0.5,
        report=report,
    )
    assert code == 4
    assert seen.count(("pkg.unset", False)) == 1
    assert seen.count(("pkg.up", True)) == 1
    assert ("pkg.unset", True) not in seen


@pytest.mark.unit
def test_an_alarm_that_raises_never_ends_the_unit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def report(_module: str, _serving: bool) -> bool:
        raise OSError("state directory is read only")

    code = worker.supervise(
        [
            [sys.executable, "-c", "raise SystemExit(78)", "-m", "pkg.unset"],
            [sys.executable, "-c", "import time; time.sleep(1); raise SystemExit(4)"],
        ],
        {},
        poll_interval=0.05,
        grace=5.0,
        report=report,
    )
    assert code == 4
    assert "OSError" in capsys.readouterr().out
