# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 judges the synthetic row and the totals once the projection has classified the synthetic run (OMN-24874).

The delegation projection writes a run's row first and classifies it from the terminal event's provenance afterwards. Until
then the Runs list labels a synthetic run organic and the totals count it (runs up by two, tokens up by both runs). R8 read the
synthetic row once, as soon as the list held it, and failed on that window. A known good lane that classifies the run after a
few reads passes; a known bad lane that keeps the synthetic run labelled organic and counted still fails, after the wait.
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


class LateClassificationLane(InMemoryLane):
    """For ``lag_reads`` list reads after a send the synthetic row reads organic and the totals count it."""

    def __init__(self, *, lag_reads: int | None) -> None:
        super().__init__()
        self._lag_reads = lag_reads
        self._list_reads_since_send = 0

    def _lagging(self) -> bool:
        return self._lag_reads is None or self._list_reads_since_send <= self._lag_reads

    def send(self, request: ModelSendRequest) -> str:
        self._list_reads_since_send = 0
        return super().send(request)

    def read_runs(self) -> tuple[ModelRunRow, ...]:
        self._list_reads_since_send += 1
        rows = super().read_runs()
        if not self._lagging():
            return rows
        return tuple(
            row.model_copy(update={"traffic_class": "organic"}) for row in rows
        )

    def read_totals(self) -> ModelTotals:
        if not self._lagging():
            return super().read_totals()
        rows = super().read_runs()
        return ModelTotals(
            runs=len(rows),
            tokens=sum(row.tokens for row in rows),
            spend_usd=sum((row.cost_usd for row in rows), start=Decimal(0)),
            savings_usd=sum((row.saved_usd for row in rows), start=Decimal(0)),
        )


def test_known_good_synthetic_run_classified_after_the_first_read_passes(
    tmp_path: Path,
) -> None:
    handler, _, _ = build(tmp_path, LateClassificationLane(lag_reads=3))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert failed(result.assertions) == [], result.detail
    assert result.conclusion is EnumScenarioConclusion.SUCCESS


def test_known_bad_synthetic_run_that_stays_organic_and_counted_still_fails(
    tmp_path: Path,
) -> None:
    handler, _, _ = build(tmp_path, LateClassificationLane(lag_reads=None))

    result = handler.handle(ModelScenarioR8RunCommand())

    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-synthetic_listed_labelled_synthetic" in result.assertions
    assert "-run_total_rose_by_one" in result.assertions
