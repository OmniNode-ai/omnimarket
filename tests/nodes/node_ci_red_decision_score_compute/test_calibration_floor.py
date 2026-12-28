# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: calibration metrics are refused below n 300 and emitted at n 300 or above."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ci_red_decision_score_compute.handlers.handler_ci_red_decision_score import (
    HandlerCiRedDecisionScore,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_report import (
    EnumCiRedCalibrationRefusal,
    ModelCiRedDecisionScoreReport,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    ModelCiRedDecisionScoreRequest,
)
from tests.nodes.node_ci_red_decision_score_compute.support import (
    SHARED,
    check,
    predicted,
)


def _report(count: int) -> ModelCiRedDecisionScoreReport:
    return HandlerCiRedDecisionScore().handle(
        ModelCiRedDecisionScoreRequest(
            eligible=tuple(
                check(f"k{i}", f"c{i}", SHARED, SHARED) for i in range(count)
            ),
            predictions=tuple(predicted(f"k{i}", SHARED, 0.9) for i in range(count)),
            threshold=0.8,
            class_pass_bar=0.95,
        )
    )


@pytest.mark.parametrize("count", [1, 299])
def test_below_the_floor_counts_are_emitted_and_metrics_refused(count: int) -> None:
    report = _report(count)

    assert report.calibration.sample_count == count
    assert report.calibration.minimum_samples == 300
    assert report.calibration.refusal is EnumCiRedCalibrationRefusal.BELOW_SAMPLE_FLOOR
    assert report.calibration.brier_score is None
    assert report.calibration.per_class_ece is None
    assert report.calibration.reliability_diagram is None
    assert report.coverage.numerator == count


@pytest.mark.parametrize("count", [300, 301])
def test_at_the_floor_every_metric_is_emitted(count: int) -> None:
    calibration = _report(count).calibration

    assert calibration.refusal is None
    # one-hot truth against (0.9, 0.05, 0.05): 0.01 + 0.0025 + 0.0025
    assert calibration.brier_score == pytest.approx(0.015)
    assert calibration.per_class_ece is not None
    assert calibration.per_class_ece[SHARED] == pytest.approx(0.1)
    assert calibration.reliability_diagram is not None
    assert sum(cell.count for cell in calibration.reliability_diagram[SHARED]) == count


def test_unresolved_rows_do_not_count_toward_the_floor() -> None:
    report = HandlerCiRedDecisionScore().handle(
        ModelCiRedDecisionScoreRequest(
            eligible=tuple(check(f"k{i}", f"c{i}", SHARED) for i in range(300)),
            predictions=tuple(predicted(f"k{i}", SHARED, 0.9) for i in range(300)),
            threshold=0.8,
            class_pass_bar=0.95,
        )
    )

    assert report.calibration.sample_count == 0
    assert report.calibration.refusal is EnumCiRedCalibrationRefusal.BELOW_SAMPLE_FLOOR
