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


class _Readings:
    """The lane's budget readings, as the probe reads them over its own connection."""

    def __init__(self, seconds_by_task_type: dict[str, int] | None) -> None:
        self._seconds = seconds_by_task_type

    async def fetch(self, query: str, task_types: list[str]) -> list[dict[str, Any]]:
        if self._seconds is None:
            raise PermissionError("no reading relation")
        assert "omninode_internal.delegation_budget_readings" in query
        assert "requested_timeout_seconds IS NULL" in query
        return [
            {"task_type": task_type, "execution_timeout_seconds": seconds}
            for task_type, seconds in self._seconds.items()
            if task_type in task_types
        ]


def _bound(readings: _Readings) -> runner_module.HandlerBound:
    return asyncio.run(runner_module.served_handler_bound(readings, [_i8().task_type]))


def test_served_bound_longer_than_the_contract_sets_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_E2E_POLL_TIMEOUT_S", raising=False)
    monkeypatch.delenv("ONEX_E2E_PROJECTION_MARGIN_S", raising=False)
    bound = _bound(_Readings({_i8().task_type: 540}))
    assert bound.seconds == 600
    assert "delegation_budget_readings" in bound.source
    assert runner_module.per_case_timeout_s(bound.seconds) > 600


@pytest.mark.parametrize("readings", [{}, {"code_generation": 1}, None])
def test_served_bound_absent_or_shorter_keeps_the_contract_deadline(
    readings: dict[str, int] | None,
) -> None:
    bound = _bound(_Readings(readings))
    assert bound.seconds == runner_module.handler_cancel_bound_s([_i8().task_type])
    assert "contract" in bound.source
    assert runner_module.per_case_timeout_s(bound.seconds) == (
        runner_module.per_case_timeout_s()
    )


def test_served_bound_and_its_source_are_named_on_a_missing_row() -> None:
    bound = _bound(_Readings({_i8().task_type: 540}))
    error = runner_module._timed_out_result(_i8(), CORRELATION, 660.0, bound).error
    assert error is not None
    assert "600s" in error
    assert bound.source in error
    assert "may still be running under a larger stored bound" in error
    assert "no runtime" not in error
    assert "cancellation" not in error


class _SlowLane(_Readings):
    """A lane holding a 540s reading whose terminal row arrives 399s after publish."""

    def __init__(self, clock: _Clock) -> None:
        super().__init__({_i8().task_type: 540})
        self._clock = clock

    async def fetchrow(self, _query: str, _correlation: str) -> dict[str, Any] | None:
        return REAL_ROW if self._clock.now >= 399 else None


def test_served_bound_holds_the_wait_past_the_contract_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_E2E_POLL_TIMEOUT_S", raising=False)
    lane = _SlowLane(_Clock(monkeypatch))
    row = asyncio.run(runner_module.wait_for_row(lane, CORRELATION))
    assert runner_module.evaluate_row(_i8(), row) == []


class _SilentLane(_Readings):
    """A lane with stored readings on which no terminal row ever lands."""

    async def fetch(self, query: str, keys: list[str]) -> list[dict[str, Any]]:
        if "delegation_events" in query:
            return []
        return await super().fetch(query, keys)

    async def close(self) -> None:
        return None


def test_served_bound_is_the_deadline_the_corpus_run_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_E2E_POLL_TIMEOUT_S", raising=False)
    monkeypatch.delenv("ONEX_E2E_PROJECTION_MARGIN_S", raising=False)
    clock = _Clock(monkeypatch)
    corpus = load_corpus()
    cases = list(corpus.integration_cases())
    lane = _SilentLane({case.task_type: 540 for case in cases})

    async def _publish(topic: str, case: ModelCorpusCase, correlation_id: str) -> None:
        return None

    async def _connect() -> _SilentLane:
        return lane

    monkeypatch.setattr(runner_module, "publish_case", _publish)
    monkeypatch.setattr(runner_module, "_command_topic", lambda: "topic")
    monkeypatch.setattr(runner_module, "connect_lane_postgres", _connect)
    scoreboard = asyncio.run(runner_module.run_corpus(corpus))
    waves = runner_module.corpus_waves(cases, runner_module.lane_serving_concurrency())
    # 540s reading + 60s terminal delivery margin + 60s projection margin
    assert clock.now == pytest.approx(660 * len(waves))
    assert len(scoreboard.results) == len(cases)
    for result in scoreboard.results:
        assert result.error is not None
        assert "within 660.0s" in result.error
        assert "600s" in result.error
