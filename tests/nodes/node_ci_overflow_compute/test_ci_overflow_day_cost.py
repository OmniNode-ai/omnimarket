# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Day-cost refusal cases for node_ci_overflow_compute."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowReason,
    ModelOverflowLimits,
)
from omnimarket.nodes.node_ci_overflow_compute.handlers.handler_ci_overflow_compute import (
    decide,
)
from tests.nodes.node_ci_overflow_compute.test_ci_overflow_decision import (
    LONG_AGO,
    NONE_OVER,
    TWO_OVER,
    _limits,
    _request,
)

pytestmark = pytest.mark.unit


def _per_run_cost() -> int:
    minutes = _limits()["workflow"]["outside_limit_minutes"]
    return minutes * 5000


def test_overflow_day_cost_one_run_at_limit_goes() -> None:
    limit = _per_run_cost()
    decision = decide(_request(TWO_OVER, LONG_AGO, cost_micro_usd_per_day=limit))
    assert decision.goes is True
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_one_run_one_below_limit_refused() -> None:
    limit = _per_run_cost() - 1
    decision = decide(_request(TWO_OVER, LONG_AGO, cost_micro_usd_per_day=limit))
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.DAY_COST
    assert decision.job is None
    assert decision.day_cost_micro_usd == _per_run_cost()
    assert decision.day_cost_limit_micro_usd == limit


def test_overflow_day_cost_three_runs_today_four_run_limit_goes() -> None:
    limit = 4 * _per_run_cost()
    decision = decide(
        _request(TWO_OVER, LONG_AGO, runs_today=3, cost_micro_usd_per_day=limit)
    )
    assert decision.goes is True
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_three_runs_today_one_below_refused() -> None:
    limit = 4 * _per_run_cost() - 1
    decision = decide(
        _request(TWO_OVER, LONG_AGO, runs_today=3, cost_micro_usd_per_day=limit)
    )
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.DAY_COST
    assert decision.job is None
    assert decision.day_cost_micro_usd == 4 * _per_run_cost()
    assert decision.day_cost_limit_micro_usd == limit


def test_overflow_day_cost_zero_price_zero_limit_goes() -> None:
    decision = decide(
        _request(
            TWO_OVER,
            LONG_AGO,
            price_micro_usd_per_minute=0,
            cost_micro_usd_per_day=0,
        )
    )
    assert decision.goes is True


def test_overflow_day_cost_zero_limit_normal_price_refused() -> None:
    decision = decide(_request(TWO_OVER, LONG_AGO, cost_micro_usd_per_day=0))
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.DAY_COST
    assert decision.day_cost_micro_usd == _per_run_cost()
    assert decision.day_cost_limit_micro_usd == 0


def test_overflow_day_cost_day_limit_takes_precedence() -> None:
    decision = decide(
        _request(TWO_OVER, LONG_AGO, runs_today=5, cost_micro_usd_per_day=0)
    )
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.DAY_LIMIT
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_shadow_mode_answers_day_cost() -> None:
    decision = decide(
        _request(
            TWO_OVER,
            LONG_AGO,
            mode=EnumOverflowMode.SHADOW,
            cost_micro_usd_per_day=0,
        )
    )
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.DAY_COST
    assert decision.day_cost_micro_usd == _per_run_cost()
    assert decision.day_cost_limit_micro_usd == 0


def test_overflow_day_cost_free_machines_answer_runners_free() -> None:
    decision = decide(_request(NONE_OVER, None, cost_micro_usd_per_day=0))
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.RUNNERS_FREE
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_unlisted_job_answers_job_not_approved() -> None:
    decision = decide(_request(TWO_OVER, LONG_AGO, jobs=[], cost_micro_usd_per_day=0))
    assert decision.goes is False
    assert decision.reason is EnumOverflowReason.JOB_NOT_APPROVED
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_allowed_start_leaves_new_fields_none() -> None:
    decision = decide(_request(TWO_OVER, LONG_AGO))
    assert decision.goes is True
    assert decision.day_cost_micro_usd is None
    assert decision.day_cost_limit_micro_usd is None


def test_overflow_day_cost_limits_missing_field_refused() -> None:
    values: dict[str, Any] = _limits()
    del values["cost_micro_usd_per_day"]
    with pytest.raises(ValidationError):
        ModelOverflowLimits.model_validate(values)


def test_overflow_day_cost_limits_negative_value_refused() -> None:
    with pytest.raises(ValidationError):
        ModelOverflowLimits.model_validate(_limits(cost_micro_usd_per_day=-1))


def test_overflow_day_cost_race_allowed_answer_reports_runs_the_money_allows() -> None:
    decision = decide(
        _request(TWO_OVER, LONG_AGO, cost_micro_usd_per_day=3 * _per_run_cost() + 1)
    )
    assert decision.goes is True
    assert decision.cost_allows_runs == 3


def test_overflow_day_cost_race_refused_answer_has_no_cost_allows_runs() -> None:
    decision = decide(_request(TWO_OVER, LONG_AGO, cost_micro_usd_per_day=0))
    assert decision.goes is False
    assert decision.cost_allows_runs is None


def test_overflow_day_cost_race_zero_price_allowed_answer_has_no_cost_allows_runs() -> (
    None
):
    decision = decide(
        _request(
            TWO_OVER,
            LONG_AGO,
            price_micro_usd_per_minute=0,
            cost_micro_usd_per_day=0,
        )
    )
    assert decision.goes is True
    assert decision.cost_allows_runs is None
