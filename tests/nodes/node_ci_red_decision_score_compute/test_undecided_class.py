# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: a class with fewer than 25 held-out examples is undecided, never passed."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ci_red_decision_score_compute.handlers.handler_ci_red_decision_score import (
    HandlerCiRedDecisionScore,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_report import (
    EnumCiRedClassStatus,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    EnumCiRedSplit,
    ModelCiRedDecisionScoreRequest,
)
from tests.nodes.node_ci_red_decision_score_compute.support import (
    FLAKY,
    REAL,
    SHARED,
    check,
    predicted,
)


def _statuses(
    count: int, model=SHARED, resolved=SHARED, calibration_extra: int = 0
) -> dict[object, EnumCiRedClassStatus]:
    eligible = [check(f"k{i}", f"c{i}", SHARED, resolved) for i in range(count)]
    eligible += [
        check(f"cal{i}", f"cal{i}", SHARED, resolved, EnumCiRedSplit.CALIBRATION)
        for i in range(calibration_extra)
    ]
    report = HandlerCiRedDecisionScore().handle(
        ModelCiRedDecisionScoreRequest(
            eligible=tuple(eligible),
            predictions=tuple(predicted(row.key, model, 0.9) for row in eligible),
            threshold=0.8,
            class_pass_bar=0.95,
        )
    )
    return {row.trial_class: row.status for row in report.by_class}


def test_twenty_four_perfect_examples_are_undecided() -> None:
    assert _statuses(24)[SHARED] is EnumCiRedClassStatus.UNDECIDED


def test_twenty_five_perfect_examples_pass() -> None:
    statuses = _statuses(25)

    assert statuses[SHARED] is EnumCiRedClassStatus.PASSED
    assert statuses[FLAKY] is EnumCiRedClassStatus.UNDECIDED
    assert statuses[REAL] is EnumCiRedClassStatus.UNDECIDED


def test_calibration_rows_do_not_count_as_held_out_examples() -> None:
    assert _statuses(24, calibration_extra=50)[SHARED] is EnumCiRedClassStatus.UNDECIDED


@pytest.mark.parametrize(("model", "resolved"), [(FLAKY, SHARED), (SHARED, FLAKY)])
def test_a_class_under_the_bar_is_not_passed(model, resolved) -> None:
    assert _statuses(25, model, resolved)[SHARED] is EnumCiRedClassStatus.NOT_PASSED


def test_a_class_with_no_resolved_example_is_undecided() -> None:
    assert _statuses(25, resolved=None)[SHARED] is EnumCiRedClassStatus.UNDECIDED
