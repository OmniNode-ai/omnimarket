# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builder's cases of node_ci_overflow_compute, written from the design's rules before any generation.

Every number is a test value. Host, repository and job names are made up.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowRead,
    EnumOverflowReason,
    EnumOverflowSignal,
    ModelOverflowDecisionRequest,
)
from omnimarket.nodes.node_ci_overflow_compute.handlers.handler_ci_overflow_compute import (
    choose_reason,
    decide,
    read_held_up,
    read_overload,
    refuse_ask,
)
from tests.nodes.node_ci_overflow_compute.test_ci_overflow_decision import (
    JOB,
    JOB_KEY,
    LONG_AGO,
    NONE_OVER,
    NOON,
    TWO_OVER,
    _ask,
    _at,
    _request,
)

pytestmark = pytest.mark.unit

OVER = EnumOverflowSignal.OVER
FREE = EnumOverflowSignal.FREE
UNKNOWN = EnumOverflowSignal.UNKNOWN
Reason = EnumOverflowReason
ON = EnumOverflowMode.ON
SHADOW = EnumOverflowMode.SHADOW
OFF = EnumOverflowMode.OFF

FRESH = _at(11, 59, 50)
BORDER = _at(11, 59, 0)
EAST = timezone(timedelta(hours=5, minutes=30))
WEST = timezone(timedelta(hours=-7))
SINCE_BORDER = _at(11, 50, 0)

OVERLOAD_CASES: dict[
    str, tuple[Any, datetime | None, dict[str, Any], EnumOverflowSignal]
] = {
    "age_exactly_at_limit_is_fresh": (
        (("A", True, BORDER), ("B", True, BORDER), ("C", False, BORDER)),
        LONG_AGO,
        {},
        OVER,
    ),
    "offsets_at_freshness_and_hold_border": (
        (
            ("A", True, BORDER.astimezone(EAST)),
            ("B", True, BORDER.astimezone(WEST)),
            ("C", False, BORDER),
        ),
        SINCE_BORDER.astimezone(EAST),
        {},
        OVER,
    ),
    "reading_stamped_after_now_passes": (
        (
            ("A", True, NOON + timedelta(seconds=30)),
            ("B", True, FRESH),
            ("C", False, FRESH),
        ),
        LONG_AGO,
        {},
        OVER,
    ),
    "same_host_twice_counts_once": (
        (
            ("A", True, FRESH),
            ("A", True, FRESH),
            ("B", False, FRESH),
            ("C", False, FRESH),
        ),
        LONG_AGO,
        {},
        FREE,
    ),
    "unconfigured_host_is_no_deciding_vote": (
        (("A", True, FRESH), ("Z", True, FRESH), ("C", False, FRESH)),
        LONG_AGO,
        {},
        UNKNOWN,
    ),
    "enough_over_but_hold_too_short_with_a_missing_host": (
        (("A", True, FRESH), ("B", True, FRESH)),
        _at(11, 59, 0),
        {},
        UNKNOWN,
    ),
    "one_missing_and_none_over_cannot_reach_the_bar": (
        (("A", False, FRESH), ("B", False, FRESH)),
        None,
        {},
        FREE,
    ),
    "enough_over_but_no_since_time_is_not_over": (
        TWO_OVER,
        None,
        {},
        FREE,
    ),
}


@pytest.mark.parametrize("name", list(OVERLOAD_CASES))
def test_ci_overflow_decision_builder_read_overload(name: str) -> None:
    hosts, since, limits, answer = OVERLOAD_CASES[name]
    request = _request(hosts, since, **limits)
    assert read_overload(request.load, request) == answer


HELD_CASES = {
    "one_below_limit": (EnumOverflowRead.COMPLETE, 6, 7, FREE),
    "exactly_the_limit": (EnumOverflowRead.COMPLETE, 7, 7, OVER),
    "above_the_limit": (EnumOverflowRead.COMPLETE, 8, 7, OVER),
    "empty_complete": (EnumOverflowRead.COMPLETE, 0, 1, FREE),
    "cut_exactly_at_limit": (EnumOverflowRead.CUT, 7, 7, OVER),
    "cut_empty": (EnumOverflowRead.CUT, 0, 1, UNKNOWN),
    "cut_one_below": (EnumOverflowRead.CUT, 6, 7, UNKNOWN),
    "failed_whatever_the_limit": (EnumOverflowRead.FAILED, None, 1, UNKNOWN),
}


@pytest.mark.parametrize("name", list(HELD_CASES))
def test_ci_overflow_decision_builder_read_held_up(name: str) -> None:
    read, count, limit, answer = HELD_CASES[name]
    request = _request(NONE_OVER, None, read=read, held=count)
    assert read_held_up(request.backlog, limit) == answer


ALPHA = {**JOB, "workflow_file": "outside-alpha.yml", "report_prefix": "alpha-report"}
BETA = {
    **JOB,
    "repository": "example-org/beta",
    "workflow_file": "outside-beta.yml",
    "report_prefix": "beta-report",
}
REFUSE_CASES: dict[
    str, tuple[dict[str, Any], EnumOverflowMode, list[dict[str, str]], Any]
] = {
    "off_beats_unapproved_and_wrong_trigger": (
        {"job_key": "nope", "is_draft": True},
        OFF,
        [JOB],
        Reason.SWITCHED_OFF,
    ),
    "unapproved_job_beats_wrong_trigger": (
        {"job_key": "nope", "is_draft": True},
        ON,
        [JOB],
        Reason.JOB_NOT_APPROVED,
    ),
    "no_jobs_listed": ({}, ON, [], Reason.JOB_NOT_APPROVED),
    "shared_key_second_repository": (
        {"repository": "example-org/beta"},
        ON,
        [ALPHA, BETA],
        None,
    ),
    "foreign_branch": (
        {"is_same_repository": False},
        ON,
        [JOB],
        Reason.TRIGGER_NOT_APPROVED,
    ),
    "not_a_pull_request_in_shadow": (
        {"is_pull_request": False},
        SHADOW,
        [JOB],
        Reason.TRIGGER_NOT_APPROVED,
    ),
    "approved_among_several": ({"job_key": JOB_KEY}, ON, [BETA, ALPHA], None),
    "same_repository_other_key": (
        {"job_key": "other"},
        ON,
        [ALPHA, BETA],
        Reason.JOB_NOT_APPROVED,
    ),
}


@pytest.mark.parametrize("name", list(REFUSE_CASES))
def test_ci_overflow_decision_builder_refuse_ask(name: str) -> None:
    ask, mode, jobs, answer = REFUSE_CASES[name]
    request = _request(TWO_OVER, LONG_AGO, ask=_ask(**ask), mode=mode, jobs=jobs)
    assert refuse_ask(request.ask, request.limits) == answer


CHOOSE_CASES = {
    "both": (OVER, OVER, Reason.OVERLOADED_AND_HELD_UP),
    "overload_alone": (OVER, FREE, Reason.MACHINES_OVERLOADED),
    "overload_with_unread_runs": (OVER, UNKNOWN, Reason.MACHINES_OVERLOADED),
    "runs_alone": (FREE, OVER, Reason.RUNS_HELD_UP),
    "runs_with_unread_hosts": (UNKNOWN, OVER, Reason.RUNS_HELD_UP),
    "both_free": (FREE, FREE, Reason.RUNNERS_FREE),
    "free_and_unread": (FREE, UNKNOWN, Reason.READING_UNKNOWN),
    "unread_and_free": (UNKNOWN, FREE, Reason.READING_UNKNOWN),
}


@pytest.mark.parametrize("name", list(CHOOSE_CASES))
def test_ci_overflow_decision_builder_choose_reason(name: str) -> None:
    overload, held_up, answer = CHOOSE_CASES[name]
    assert choose_reason(overload, held_up) == answer


def _shifted(
    request: ModelOverflowDecisionRequest, by: timedelta
) -> ModelOverflowDecisionRequest:
    """The same readings and question, moved as a whole to another time."""
    data = request.model_dump()
    data["now"] += by
    data["ask"]["asked_at"] += by
    data["load"]["overtaxed_since"] += by
    for host in data["load"]["hosts"]:
        host["seen_at"] += by
    return ModelOverflowDecisionRequest.model_validate(data)


USED_UP = {"outside_runs_per_day": 0}
DECIDE_CASES: dict[
    str, tuple[ModelOverflowDecisionRequest, bool, EnumOverflowReason]
] = {
    "day_limit_zero_with_both_over": (
        _request(TWO_OVER, LONG_AGO, held=10, runs_today=0, **USED_UP),
        False,
        Reason.DAY_LIMIT,
    ),
    "off_with_unapproved_wrong_trigger_and_used_day": (
        _request(
            TWO_OVER,
            LONG_AGO,
            runs_today=9,
            ask=_ask(job_key="nope", is_draft=True),
            mode=OFF,
        ),
        False,
        Reason.SWITCHED_OFF,
    ),
    "free_with_used_day_in_shadow": (
        _request(NONE_OVER, None, runs_today=5, mode=SHADOW),
        False,
        Reason.RUNNERS_FREE,
    ),
    "used_day_in_shadow_is_day_limit": (
        _request(TWO_OVER, LONG_AGO, runs_today=6, mode=SHADOW),
        False,
        Reason.DAY_LIMIT,
    ),
    "both_signals_go": (
        _request(TWO_OVER, LONG_AGO, held=11, runs_today=4),
        True,
        Reason.OVERLOADED_AND_HELD_UP,
    ),
    "refused_job_is_given_no_job": (
        _request(TWO_OVER, LONG_AGO, held=10, ask=_ask(is_draft=True)),
        False,
        Reason.TRIGGER_NOT_APPROVED,
    ),
    "request_time_far_from_machine_clock": (
        _shifted(_request(TWO_OVER, LONG_AGO), timedelta(days=-4000)),
        True,
        Reason.MACHINES_OVERLOADED,
    ),
    "unread_both": (
        _request((), None, read=EnumOverflowRead.FAILED, held=None),
        False,
        Reason.READING_UNKNOWN,
    ),
}


@pytest.mark.parametrize("name", list(DECIDE_CASES))
def test_ci_overflow_decision_builder_decide(name: str) -> None:
    request, goes, reason = DECIDE_CASES[name]
    answer = decide(request)
    assert (answer.goes, answer.reason) == (goes, reason)
    assert answer.overload == read_overload(request.load, request)
    assert answer.held_up == read_held_up(request.backlog, request.limits.held_up_runs)
    assert answer.overtaxed_since == request.load.overtaxed_since
    assert answer.day_limit == request.limits.outside_runs_per_day
    assert answer.ask_id == request.ask.ask_id
    assert (answer.job is not None) == goes


def test_ci_overflow_decision_builder_job_is_the_exact_match() -> None:
    request = _request(
        TWO_OVER,
        LONG_AGO,
        ask=_ask(repository="example-org/beta"),
        jobs=[ALPHA, BETA],
    )
    job = decide(request).job
    assert job is not None
    assert job.model_dump() == BETA
