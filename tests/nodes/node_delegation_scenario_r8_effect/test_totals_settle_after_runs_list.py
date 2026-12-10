# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 waits for the totals to catch up with the Runs list (OMN-24874).

The metering summary is refreshed on an interval, so the Runs list can hold the organic control while the totals still
read the old spend and savings. A known good lane whose totals catch up within the wait passes; a known bad lane whose
spend never rises still fails after the wait, and a lane that counts a synthetic run fails at once, without waiting.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket.models.model_delegation_scenario import EnumScenarioConclusion
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_lane import (
    InMemoryLane,
    ModelTotals,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    ModelScenarioR8RunCommand,
)
from tests.nodes.node_delegation_scenario_r8_effect.test_golden_chain_scenario_r8_effect import (
    build,
    failed,
)

pytestmark = pytest.mark.unit


class LaggingTotalsLane(InMemoryLane):
    """Runs and tokens are counted at once; spend and savings read the old figure for ``lag_reads`` reads after a send."""

    def __init__(self, *, lag_reads: int | None, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._lag_reads = lag_reads
        self._reads_since_send = 0

    def send(self, request):  # type: ignore[no-untyped-def]
        self._reads_since_send = 0
        return super().send(request)

    def read_totals(self) -> ModelTotals:
        fresh = super().read_totals()
        self._reads_since_send += 1
        if self._lag_reads is not None and self._reads_since_send > self._lag_reads:
            return fresh
        return ModelTotals(
            runs=fresh.runs,
            tokens=fresh.tokens,
            spend_usd=Decimal(0),
            savings_usd=Decimal(0),
        )


def test_known_good_totals_that_catch_up_within_the_wait_pass(tmp_path: Path) -> None:
    # Reads: before (1, lag does not matter, nothing sent), then after the sends: first reads lag, a later one is fresh.
    handler, _, _ = build(tmp_path, LaggingTotalsLane(lag_reads=3))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert failed(result.assertions) == [], result.detail
    assert result.conclusion is EnumScenarioConclusion.SUCCESS


def test_known_bad_spend_that_never_rises_still_fails(tmp_path: Path) -> None:
    handler, _, _ = build(tmp_path, LaggingTotalsLane(lag_reads=None))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-spend_total_rose_by_organic_cost" in result.assertions
    assert "-savings_total_rose_by_organic_saved" in result.assertions


def test_counted_synthetic_run_fails_without_waiting(tmp_path: Path) -> None:
    from tests.nodes.node_delegation_scenario_r8_effect.test_golden_chain_scenario_r8_effect import (
        Clock,
    )

    clock = Clock()
    handler, _, _ = build(tmp_path, InMemoryLane(count_synthetic=True), clock=clock)

    result = handler.handle(ModelScenarioR8RunCommand())

    assert "-run_total_rose_by_one" in result.assertions
    assert clock.slept == []
