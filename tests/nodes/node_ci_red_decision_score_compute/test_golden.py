# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: a hand-computed 40-row held-out fixture, reproduced exactly.

The rows, in order (threshold 0.8; "conf" is a top probability of 0.9, "low" is 0.5):

    n   controller  model  resolved  prediction
    10  shared      shared shared    conf
    6   flaky       flaky  flaky     conf
    4   real        real   real      conf
    4   flaky       real   flaky     conf
    2   flaky       real   real      conf
    2   real        real   none      conf
    6   real        real   none      low
    2   real        shared none      low
    3   shared      -      none      refused (1), pending (1), no prediction row (1)
    1   real        -      none      pending

By hand: eligible 40, confident 28, agreement with the controller on the confident rows 22/28, resolved accuracy
22/26, agreement over every predicted row 28/36. Components are the rows taken four at a time in order.
The four interval bounds were computed once by a separate script over the same component counts (random.Random(20261222),
2000 resamples, nearest-rank 2.5 and 97.5 percentiles) and are pinned as literals.
"""

from __future__ import annotations

from omnimarket.nodes.node_ci_red_decision_score_compute.handlers.handler_ci_red_decision_score import (
    HandlerCiRedDecisionScore,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_report import (
    EnumCiRedClassStatus,
    ModelCiRedRate,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    EnumCiRedPredictionStatus,
    ModelCiRedBaseline,
    ModelCiRedDecisionScoreRequest,
)
from tests.nodes.node_ci_red_decision_score_compute.support import (
    FLAKY,
    REAL,
    SHARED,
    check,
    predicted,
    unanswered,
)

GROUPS = (
    (10, SHARED, SHARED, SHARED, 0.9),
    (6, FLAKY, FLAKY, FLAKY, 0.9),
    (4, REAL, REAL, REAL, 0.9),
    (4, FLAKY, REAL, FLAKY, 0.9),
    (2, FLAKY, REAL, REAL, 0.9),
    (2, REAL, REAL, None, 0.9),
    (6, REAL, REAL, None, 0.5),
    (2, REAL, SHARED, None, 0.5),
)


def _request() -> ModelCiRedDecisionScoreRequest:
    eligible = []
    predictions = []
    index = 0
    for count, controller, model, resolved, probability in GROUPS:
        for _ in range(count):
            key = f"k{index:02d}"
            eligible.append(check(key, f"c{index // 4}", controller, resolved))
            predictions.append(predicted(key, model, probability))
            index += 1
    for controller in (SHARED, SHARED, SHARED, REAL):
        eligible.append(check(f"k{index:02d}", f"c{index // 4}", controller))
        index += 1
    predictions.append(unanswered("k36", EnumCiRedPredictionStatus.REFUSED))
    predictions.append(unanswered("k37", EnumCiRedPredictionStatus.PENDING))
    predictions.append(unanswered("k39", EnumCiRedPredictionStatus.PENDING))
    return ModelCiRedDecisionScoreRequest(
        eligible=tuple(eligible),
        predictions=tuple(predictions),
        threshold=0.8,
        class_pass_bar=0.95,
        baselines=(
            ModelCiRedBaseline(
                name="few_shot",
                answers={f"k{i:02d}": "lint" for i in range(40)},
                kind_to_class={"lint": REAL},
            ),
        ),
    )


def _counts(rate: ModelCiRedRate) -> tuple[int, int]:
    return rate.numerator, rate.denominator


def test_forty_prediction_fixture_reproduces_the_hand_computed_numbers() -> None:
    report = HandlerCiRedDecisionScore().handle(_request())

    assert (report.eligible_count, report.confident_count) == (40, 28)
    assert _counts(report.coverage) == (28, 40)
    assert report.coverage.value == 0.7
    assert _counts(report.confident_agreement) == (22, 28)
    assert _counts(report.resolved_accuracy) == (22, 26)
    assert _counts(report.agreement) == (28, 36)
    assert report.threshold == 0.8
    assert report.threshold_source == "supplied"
    assert report.result_defined is True
    assert (report.coverage.ci_low, report.coverage.ci_high) == (0.4, 1.0)
    assert report.confident_agreement.ci_low == 0.5
    assert report.confident_agreement.ci_high == 1.0


def test_agreement_by_class_and_resolution_rate() -> None:
    report = HandlerCiRedDecisionScore().handle(_request())
    by_class = {row.trial_class: row for row in report.by_class}

    assert [by_class[c].examples for c in (SHARED, FLAKY, REAL)] == [13, 12, 15]
    assert _counts(by_class[SHARED].agreement) == (10, 10)
    assert _counts(by_class[FLAKY].agreement) == (6, 12)
    assert _counts(by_class[REAL].agreement) == (12, 14)
    assert _counts(by_class[REAL].confident_agreement) == (6, 6)
    assert _counts(by_class[FLAKY].resolved_accuracy) == (8, 12)
    assert _counts(by_class[SHARED].resolution_rate) == (10, 13)
    assert _counts(by_class[REAL].resolution_rate) == (4, 15)
    assert {row.status for row in report.by_class} == {EnumCiRedClassStatus.UNDECIDED}


def test_would_have_changed_and_baselines() -> None:
    report = HandlerCiRedDecisionScore().handle(_request())

    assert [row.key for row in report.would_have_changed] == [
        "k20", "k21", "k22", "k23", "k24", "k25", "k34", "k35",
    ]  # fmt: skip
    majority, few_shot = report.baselines
    assert (majority.name, majority.predicted_class) == ("majority_class", REAL)
    assert _counts(majority.agreement) == (15, 40)
    assert _counts(majority.confident_agreement) == (6, 28)
    assert _counts(majority.resolved_accuracy) == (6, 26)
    assert few_shot.name == "few_shot"
    assert _counts(few_shot.agreement) == (15, 40)


def test_report_is_identical_when_the_input_rows_are_reordered() -> None:
    request = _request()
    reordered = request.model_copy(
        update={
            "eligible": tuple(reversed(request.eligible)),
            "predictions": tuple(reversed(request.predictions)),
        }
    )
    handler = HandlerCiRedDecisionScore()

    assert handler.handle(request) == handler.handle(reordered)
