# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A request with impossible settings or records is refused as a whole. Every number is a test value."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.ci_overflow import (
    EnumOverflowRead,
    ModelOverflowAsk,
    ModelOverflowBacklog,
    ModelOverflowLimits,
)
from tests.nodes.node_ci_overflow_compute.test_ci_overflow_decision import (
    JOB,
    _ask,
    _limits,
)

pytestmark = pytest.mark.unit

WORKFLOW: dict[str, int] = _limits()["workflow"]
OTHER = {**JOB, "job_key": "other", "report_prefix": "other-report"}

IMPOSSIBLE: dict[str, dict[str, Any]] = {
    "job_twice": {"jobs": [JOB, {**OTHER, "job_key": JOB["job_key"]}]},
    "report_prefix_twice": {
        "jobs": [JOB, {**OTHER, "report_prefix": JOB["report_prefix"]}]
    },
    "no_runner_host": {"runner_hosts": []},
    "runner_host_twice": {"runner_hosts": ["A", "A"]},
    "load_bar_zero": {"host_load_bar": 0},
    "pressure_bar_zero": {"host_pressure_bar": 0},
    "no_overloaded_host_needed": {"min_overloaded_hosts": 0},
    "more_hosts_needed_than_listed": {"min_overloaded_hosts": 4},
    "negative_hold": {"overload_hold_seconds": -1},
    "reading_age_zero": {"host_reading_max_age_seconds": 0},
    "held_up_minutes_zero": {"held_up_minutes": 0},
    "oldest_not_above": {"held_up_oldest_minutes": 10},
    "held_up_runs_zero": {"held_up_runs": 0},
    "day_limit_negative": {"outside_runs_per_day": -1},
    "day_limit_too_high": {"outside_runs_per_day": 101},
    "start_limit_zero": {"start_limit_seconds": 0},
    "finish_limit_zero": {"finish_limit_seconds": 0},
    "caller_gone_at_twice_the_question": {"caller_gone_seconds": 70},
    "outside_lifetime_at_the_floor": {"outside_lifetime_minutes": 1472},
    "look_too_often": {"look_every_seconds": 59},
    "negative_price": {"price_micro_usd_per_minute": -1},
    "keep_not_above_start": {"keep_minutes": 2},
    "waiting_job_limit_too_short": {"workflow": {**WORKFLOW, "limit_minutes": 19}},
    "outside_limit_below_finish": {
        "workflow": {**WORKFLOW, "outside_limit_minutes": 9}
    },
    "sleep_zero": {"workflow": {**WORKFLOW, "sleep_seconds": 0}},
    "question_limit_zero": {"workflow": {**WORKFLOW, "question_limit_seconds": 0}},
    "stop_margin_zero": {"workflow": {**WORKFLOW, "stop_margin_minutes": 0}},
}


@pytest.mark.parametrize("name", list(IMPOSSIBLE))
def test_ci_overflow_decision_records_refuse_impossible_limits(name: str) -> None:
    ModelOverflowLimits.model_validate(_limits())
    with pytest.raises(ValidationError):
        ModelOverflowLimits.model_validate(_limits(**IMPOSSIBLE[name]))


@pytest.mark.parametrize(
    ("read", "count"),
    [
        (EnumOverflowRead.FAILED, 1),
        (EnumOverflowRead.COMPLETE, None),
        (EnumOverflowRead.CUT, None),
    ],
)
def test_ci_overflow_decision_records_refuse_a_wrong_count(
    read: EnumOverflowRead, count: int | None
) -> None:
    with pytest.raises(ValidationError):
        ModelOverflowBacklog(read=read, held_up_runs=count)


@pytest.mark.parametrize(
    "changed",
    [
        {"head_commit": "a" * 39},
        {"tested_commit": "g" * 40},
        {"asked_at": "2026-12-27T12:00:00"},
    ],
)
def test_ci_overflow_decision_records_refuse_an_impossible_question(
    changed: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ModelOverflowAsk.model_validate(_ask(**changed))
