# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20521: a run that selects 0 after a nonzero deferred count is a read failure.

Recorded numbers (five whys 2026-12-11T09:32Z): zero-flip streak 366, runs of selected=12 open=12
held=200, deferred 2963 rising to 3023. A closer that then reads selected=0 with 3023 deferred read
nothing it should have read; the run is reported as a read failure, never as a clean run.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.dod_closeout_sweep import (
    ModelDodCloseoutDecisionRequest,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)

pytestmark = pytest.mark.unit


def _summary(
    run: str, *, selected: int, deferred: int, held: int = 200
) -> dict[str, Any]:
    ids = [f"OMN-{i}" for i in range(1, selected + 1)]
    return {
        "run_key": run,
        "selected": ids,
        "flipped": [],
        "open": [
            {"id": i, "unmet": [{"reason": "binding refused (no-cwd)"}]} for i in ids
        ],
        "refused_bindings": [],
        "held_for_amendment": [f"OMN-H{n}" for n in range(held)],
        "deferred_count": deferred,
        "apply": True,
        "candidate_sources": {i: ["merged"] for i in ids},
    }


def _complete(rows: list[str], run: dict[str, Any], stamp: str) -> Any:
    return HandlerDodCloseoutSweep().handle(
        ModelDodCloseoutDecisionRequest.model_validate(
            {
                "kind": "completion",
                "date": "2026-12-11",
                "clock_utc": stamp,
                "ledger_rows": rows,
                "run_summary": run,
            }
        )
    )


def _history(runs: int) -> list[str]:
    rows: list[str] = []
    for n in range(runs):
        deferred = 2963 + (n * 60) // runs
        stamp = f"2026-12-{9 + n // 200:02d}T{n % 24:02d}:{n % 60:02d}:00Z"
        result = _complete(
            rows,
            _summary(f"run{n:04d}", selected=12, deferred=deferred),
            stamp,
        )
        assert not result.read_failure
        rows.extend(r for r in result.completion_rows if "| TERMINAL |" in r)
    return rows


def test_recorded_runs_a_selected_zero_run_after_a_deferred_backlog_is_a_read_failure() -> (
    None
):
    rows = _history(366)
    result = _complete(
        rows,
        _summary("2026-12-11T0945Z", selected=0, deferred=3023),
        "2026-12-11T09:50:00Z",
    )
    assert result.zero_flip_streak == 367
    assert result.read_failure is True
    assert result.zero_flip_reading is None
    out = result.completion_rows
    assert out is not None
    assert any("state=read-failure" in r and "| STATUS |" in r for r in out)
    terminal = out[-1]
    assert "| TERMINAL |" in terminal
    assert "outcome=read-failure" in terminal


def test_a_selected_zero_run_with_no_deferred_backlog_ever_is_not_a_read_failure() -> (
    None
):
    # CONTROL: nothing was deferred before or now, so nothing was missed.
    result = _complete(
        [], _summary("r1", selected=0, deferred=0, held=0), "2026-12-11T09:50:00Z"
    )
    assert not result.read_failure


def test_a_selected_twelve_run_with_the_same_backlog_stays_a_zero_flip_reading() -> (
    None
):
    # CONTROL: the recorded selected=12 run is the working-closer zero-flip, not a read failure.
    rows = _history(3)
    result = _complete(
        rows,
        _summary("2026-12-11T0945Z", selected=12, deferred=3023),
        "2026-12-11T09:50:00Z",
    )
    assert not result.read_failure
    assert result.zero_flip_reading is not None


def test_the_prior_runs_deferred_count_alone_makes_selected_zero_a_read_failure() -> (
    None
):
    rows = _history(2)
    result = _complete(
        rows, _summary("rz", selected=0, deferred=0, held=0), "2026-12-11T09:50:00Z"
    )
    assert result.read_failure is True
