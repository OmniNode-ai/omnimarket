# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 judges the totals against the organic run's row as the Runs list holds it when the totals settle (OMN-24874).

The Runs list falls back to ``delegation_events.cost_savings_usd`` (0.0 for an organic run) until the savings projection
writes its estimate row; the totals include the estimate as soon as it lands. A row read once, before that, reads saved
0.0 while the totals rose by the estimate. A known good lane whose row catches up passes; a known bad lane whose row stays
0.0 while the totals rose still fails, after the wait.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket.models.model_delegation_scenario import EnumScenarioConclusion
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_lane import (
    InMemoryLane,
    ModelRunRow,
    ModelSendRequest,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    ModelScenarioR8RunCommand,
)
from tests.nodes.node_delegation_scenario_r8_effect.test_golden_chain_scenario_r8_effect import (
    build,
    failed,
)

pytestmark = pytest.mark.unit


class LateEstimateLane(InMemoryLane):
    """The totals count the run's saving at once; the Runs list reads 0.0 for the saving for ``lag_reads`` list reads."""

    def __init__(self, *, lag_reads: int | None) -> None:
        super().__init__()
        self._lag_reads = lag_reads
        self._list_reads_since_send = 0

    def send(self, request: ModelSendRequest) -> str:
        self._list_reads_since_send = 0
        return super().send(request)

    def read_runs(self) -> tuple[ModelRunRow, ...]:
        self._list_reads_since_send += 1
        rows = super().read_runs()
        if self._lag_reads is None or self._list_reads_since_send <= self._lag_reads:
            return tuple(
                row.model_copy(update={"saved_usd": Decimal(0)}) for row in rows
            )
        return rows


def test_known_good_row_whose_saving_lands_after_the_first_read_passes(
    tmp_path: Path,
) -> None:
    handler, _, _ = build(tmp_path, LateEstimateLane(lag_reads=1))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert failed(result.assertions) == [], result.detail
    assert result.conclusion is EnumScenarioConclusion.SUCCESS


def test_known_bad_row_that_never_shows_the_saving_still_fails(tmp_path: Path) -> None:
    handler, _, _ = build(tmp_path, LateEstimateLane(lag_reads=None))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-savings_total_rose_by_organic_saved" in result.assertions
