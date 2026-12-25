# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4: refused and pending rows stay in the coverage denominator; intervals resample whole components."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_ci_red_decision_score_compute.handlers.handler_ci_red_decision_score import (
    HandlerCiRedDecisionScore,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    EnumCiRedPredictionStatus,
    EnumCiRedSplit,
    ModelCiRedDecisionScoreRequest,
)
from tests.nodes.node_ci_red_decision_score_compute.support import (
    SHARED,
    check,
    predicted,
    unanswered,
)


def _two_components() -> ModelCiRedDecisionScoreRequest:
    """Component a: ten confident rows. Component b: refused, pending and unsent rows only."""
    eligible = [check(f"a{i}", "a", SHARED, SHARED) for i in range(10)]
    eligible += [check(f"b{i}", "b", SHARED, SHARED) for i in range(10)]
    predictions = [predicted(f"a{i}", SHARED, 0.9) for i in range(10)]
    predictions += [
        unanswered(f"b{i}", EnumCiRedPredictionStatus.REFUSED) for i in range(4)
    ]
    predictions += [
        unanswered(f"b{i}", EnumCiRedPredictionStatus.PENDING) for i in range(4, 7)
    ]
    return ModelCiRedDecisionScoreRequest(
        eligible=tuple(eligible),
        predictions=tuple(predictions),
        threshold=0.8,
        class_pass_bar=0.95,
    )


def test_refused_pending_and_unsent_rows_stay_in_the_coverage_denominator() -> None:
    report = HandlerCiRedDecisionScore().handle(_two_components())

    assert (report.coverage.numerator, report.coverage.denominator) == (10, 20)
    assert (report.refused_count, report.pending_count) == (4, 6)
    assert report.confident_agreement.denominator == 10


def test_intervals_resample_whole_components_not_rows() -> None:
    coverage = HandlerCiRedDecisionScore().handle(_two_components()).coverage

    # two components drawn with replacement give 0.0, 0.5 or 1.0; each end has probability 1/4.
    # A row-level bootstrap of 10 of 20 would give an interval near 0.3 to 0.7.
    assert (coverage.ci_low, coverage.ci_high) == (0.0, 1.0)


def _calibrated(probability_of_wrong_row: float) -> ModelCiRedDecisionScoreRequest:
    """Calibration split: 19 right rows at 0.9 and one wrong row; held-out: two rows."""
    eligible = [
        check(f"cal{i}", f"cal{i}", SHARED, split=EnumCiRedSplit.CALIBRATION)
        for i in range(20)
    ]
    eligible += [check("h0", "h0", SHARED), check("h1", "h1", SHARED)]
    predictions = [predicted(f"cal{i}", SHARED, 0.9) for i in range(19)]
    predictions.append(
        predicted("cal19", list(type(SHARED))[1], probability_of_wrong_row)
    )
    predictions += [predicted("h0", SHARED, 0.95), predicted("h1", SHARED, 0.4)]
    return ModelCiRedDecisionScoreRequest(
        eligible=tuple(eligible),
        predictions=tuple(predictions),
        class_pass_bar=0.95,
    )


def test_threshold_is_the_lowest_calibration_probability_reaching_the_target() -> None:
    report = HandlerCiRedDecisionScore().handle(_calibrated(0.6))

    # at 0.6 agreement is 19/20 = 0.95
    assert report.threshold == 0.6
    assert report.threshold_source == "calibration_split"
    assert report.calibration_predictions_sha256 is not None
    assert (report.coverage.numerator, report.coverage.denominator) == (1, 2)


def test_no_qualifying_threshold_leaves_the_result_undefined() -> None:
    request = _calibrated(0.99)
    wrong = tuple(predicted(f"cal{i}", list(type(SHARED))[1], 0.9) for i in range(19))
    report = HandlerCiRedDecisionScore().handle(
        request.model_copy(update={"predictions": wrong + request.predictions[19:]})
    )

    assert report.threshold is None
    assert report.threshold_source == "none_qualifies"
    assert report.result_defined is False
    assert (report.coverage.numerator, report.coverage.denominator) == (0, 2)


def test_a_prediction_for_an_ineligible_key_is_refused() -> None:
    with pytest.raises(ValidationError, match="not an eligible check"):
        ModelCiRedDecisionScoreRequest(
            eligible=(check("a", "a", SHARED),),
            predictions=(predicted("b", SHARED, 0.9),),
            class_pass_bar=0.95,
        )


def test_a_component_in_two_splits_is_refused() -> None:
    with pytest.raises(ValidationError, match="two splits"):
        ModelCiRedDecisionScoreRequest(
            eligible=(
                check("a", "x", SHARED),
                check("b", "x", SHARED, split=EnumCiRedSplit.CALIBRATION),
            ),
            predictions=(),
            class_pass_bar=0.95,
        )
