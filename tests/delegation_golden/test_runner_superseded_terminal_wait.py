# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe waits for the terminal that replaces a budget-timeout row, on a lane whose address is injected (OMN-28158).

Recorded on the lab development lane, 2026-12-21, case I8, correlation 97bc3852: local attempts of 83, 172 and 98
seconds, a budget-timeout row at 20:30:40.884667Z and the real ``failed`` terminal at 20:31:44.707519Z, 63.8 seconds
later. The probe stopped waiting at 60 and scored a correct refusal as a timeout.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

import tests.delegation_golden.runner as runner_module
from tests.delegation_golden.corpus_loader import ModelCorpusCase, load_corpus

pytestmark = pytest.mark.unit

CORRELATION = "97bc3852-7f66-4fe3-bb5f-b0ccd0fe0197"
REPLACED_AFTER_S = 63.8
TIMEOUT_ROW: dict[str, Any] = {
    "correlation_id": CORRELATION,
    "timestamp": "2026-12-21T20:30:40.884667+00:00",
    "task_type": "code_generation",
    "model_name": "not routed (timeout)",
    "delegated_to": "not routed (timeout)",
    "terminal_ok": False,
    "quality_gate_passed": False,
    "quality_gate_detail": "delegation exceeded its handler execution budget",
    "tokens_input": 0,
    "tokens_output": 0,
    "cost_usd": 0.0,
}
REAL_ROW: dict[str, Any] = {
    **TIMEOUT_ROW,
    "timestamp": "2026-12-21T20:31:44.707519+00:00",
    "model_name": "a-local-model",
    "delegated_to": "a-local-model",
    "quality_gate_detail": "pre_filter_rejected: actual_score=0.640 required_bar=0.850",
    "tokens_input": 266,
    "tokens_output": 2498,
}


class _Clock:
    """A clock that moves only when the probe sleeps, so a two-minute wait costs nothing."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        monkeypatch.setattr(runner_module.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(runner_module.asyncio, "sleep", self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.now += seconds


class _Lane:
    """The row the projection holds at the clock's time."""

    def __init__(self, clock: _Clock, replaced_after: float | None) -> None:
        self._clock, self._after = clock, replaced_after

    async def fetchrow(self, _query: str, _correlation: str) -> dict[str, Any]:
        if self._after is not None and self._clock.now >= self._after:
            return REAL_ROW
        return TIMEOUT_ROW


def _i8() -> ModelCorpusCase:
    return next(c for c in load_corpus().integration_cases() if c.id == "I8")


def test_the_recorded_run_is_scored_on_its_real_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane = _Lane(_Clock(monkeypatch), REPLACED_AFTER_S)
    row = asyncio.run(runner_module.settle_row(lane, CORRELATION, TIMEOUT_ROW))
    assert runner_module.row_terminal(row) == "failed"
    assert runner_module.evaluate_row(_i8(), row) == []


def test_a_timeout_row_that_is_never_replaced_still_fails_as_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock(monkeypatch)
    row = asyncio.run(
        runner_module.settle_row(_Lane(clock, None), CORRELATION, TIMEOUT_ROW)
    )
    assert "delegation timeout" in runner_module.evaluate_row(_i8(), row)[0]
    assert clock.now == pytest.approx(runner_module.superseded_terminal_wait_s())


def test_the_wait_never_ends_before_the_job_budget_counts_it() -> None:
    """The nightly's job budget is derived from the same number, so a longer wait cannot be cut off."""
    waves = -(-9 // runner_module.lane_serving_concurrency())
    assert runner_module.corpus_wall_clock_ceiling_s(9) == waves * (
        runner_module.per_case_timeout_s()
        + max(
            runner_module.superseded_terminal_wait_s(),
            runner_module.projection_margin_s(),
        )
    )


INJECTED_LANE = next(
    iter(runner_module._KNOWN_LANES - runner_module._COMMITTED_ADDRESS_LANES)
)
INJECTED = {
    "ONEX_E2E_KAFKA_BOOTSTRAP": "broker.example:30094",
    "ONEX_E2E_POSTGRES_HOST": "db.example",
    "ONEX_E2E_POSTGRES_PORT": "45432",
}


@pytest.mark.parametrize("absent", sorted(INJECTED))
def test_a_lane_with_an_injected_address_refuses_to_run_without_one(
    monkeypatch: pytest.MonkeyPatch, absent: str
) -> None:
    for name, value in INJECTED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(absent)
    with pytest.raises(runner_module.LaneNotPublishableError, match=absent):
        runner_module.resolve_lane_bus(INJECTED_LANE)


def test_a_lane_with_an_injected_address_uses_it_and_the_overlays_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ci_bus_lanes import load_lane_overlay, resolve_lane_security

    for name, value in INJECTED.items():
        monkeypatch.setenv(name, value)
    address, *transport = runner_module.resolve_lane_bus(INJECTED_LANE)
    assert address == INJECTED["ONEX_E2E_KAFKA_BOOTSTRAP"]
    assert tuple(transport) == resolve_lane_security(load_lane_overlay(), INJECTED_LANE)


def test_no_database_address_of_the_injected_lane_is_committed_in_the_runner() -> None:
    assert "15436" not in Path(runner_module.__file__).read_text(encoding="utf-8")
