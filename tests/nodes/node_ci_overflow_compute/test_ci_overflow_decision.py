# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Visible cases of node_ci_overflow_compute: every row of the design's tables C1 to C5 (OMN-28667).

Every expected answer is copied from the design by hand. Every number below is a TEST VALUE:
the node takes each limit from the request and holds none of its own. Host, repository and job
names are made up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowRead,
    EnumOverflowReason,
    EnumOverflowSignal,
    ModelOverflowDecision,
    ModelOverflowDecisionRequest,
)
from omnimarket.models.model_code_job import ModelCodeInterface
from omnimarket.nodes.node_ci_overflow_compute.handlers.handler_ci_overflow_compute import (
    HandlerCiOverflowCompute,
    choose_reason,
    decide,
    read_held_up,
    read_overload,
    refuse_ask,
)

pytestmark = pytest.mark.unit

NOON = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
ASK_ID = "11111111-1111-1111-1111-111111111111"
REPOSITORY = "example-org/alpha"
JOB_KEY = "unit"
JOB = {
    "repository": REPOSITORY,
    "job_key": JOB_KEY,
    "workflow_file": "outside-unit.yml",
    "report_prefix": "unit-report",
}

OVER = EnumOverflowSignal.OVER
FREE = EnumOverflowSignal.FREE
UNKNOWN = EnumOverflowSignal.UNKNOWN
Reason = EnumOverflowReason

Hosts = tuple[tuple[str, bool, datetime], ...]


def _at(hour: int, minute: int, second: int) -> datetime:
    return datetime(2026, 12, 27, hour, minute, second, tzinfo=UTC)


FRESH = _at(11, 59, 50)


def _limits(**changed: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "mode": EnumOverflowMode.ON,
        "jobs": [JOB],
        "runner_hosts": ["A", "B", "C"],
        "host_load_bar": 1.5,
        "host_pressure_bar": 60.0,
        "min_overloaded_hosts": 2,
        "overload_hold_seconds": 600,
        "host_reading_max_age_seconds": 60,
        "held_up_minutes": 10,
        "held_up_oldest_minutes": 30,
        "held_up_runs": 10,
        "outside_runs_per_day": 5,
        "start_limit_seconds": 120,
        "finish_limit_seconds": 600,
        "caller_gone_seconds": 90,
        "outside_lifetime_minutes": 1500,
        "look_every_seconds": 60,
        "price_micro_usd_per_minute": 5000,
        "cost_micro_usd_per_day": 1_000_000_000_000,
        "keep_minutes": 60,
        "workflow": {
            "sleep_seconds": 20,
            "question_limit_seconds": 15,
            "limit_minutes": 30,
            "stop_margin_minutes": 1,
            "outside_limit_minutes": 30,
        },
    }
    values.update(changed)
    return values


def _ask(**changed: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "ask_id": ASK_ID,
        "repository": REPOSITORY,
        "job_key": JOB_KEY,
        "pull_request": 7,
        "workflow_run_id": 100,
        "workflow_run_attempt": 1,
        "asked_at": NOON,
        "is_pull_request": True,
        "is_same_repository": True,
        "is_draft": False,
        "ref": "refs/pull/7/merge",
        "head_commit": "a" * 40,
        "tested_commit": "b" * 40,
    }
    values.update(changed)
    return values


def _request(
    hosts: Hosts,
    since: datetime | None,
    *,
    held: int | None = 0,
    read: EnumOverflowRead = EnumOverflowRead.COMPLETE,
    runs_today: int = 0,
    ask: dict[str, Any] | None = None,
    **limits: Any,
) -> ModelOverflowDecisionRequest:
    return ModelOverflowDecisionRequest.model_validate(
        {
            "ask": ask or _ask(),
            "backlog": {"read": read, "held_up_runs": held},
            "load": {
                "hosts": [
                    {"host": h, "is_over": over, "seen_at": seen}
                    for h, over, seen in hosts
                ],
                "overtaxed_since": since,
                "last_recovery_at": None,
            },
            "runs_today": runs_today,
            "limits": _limits(**limits),
            "now": NOON,
        }
    )


TWO_OVER: Hosts = (("A", True, FRESH), ("B", True, FRESH), ("C", False, FRESH))
ONE_OVER: Hosts = (("A", True, FRESH), ("B", False, FRESH), ("C", False, FRESH))
NONE_OVER: Hosts = (("A", False, FRESH), ("B", False, FRESH), ("C", False, FRESH))
LONG_AGO = _at(11, 40, 0)


class Overload(NamedTuple):
    hosts: Hosts
    since: datetime | None
    answer: EnumOverflowSignal


C1 = {
    "row1_two_over_for_the_hold": Overload(TWO_OVER, _at(11, 50, 0), OVER),
    "row2_one_second_short_of_hold": Overload(TWO_OVER, _at(11, 50, 1), FREE),
    "row3_one_over_all_fresh": Overload(ONE_OVER, None, FREE),
    "row4_second_over_host_is_old": Overload(
        (("A", True, FRESH), ("B", True, _at(11, 58, 59)), ("C", False, FRESH)),
        LONG_AGO,
        UNKNOWN,
    ),
    "row5_one_host_never_seen": Overload(
        (("A", True, FRESH), ("C", False, FRESH)), LONG_AGO, UNKNOWN
    ),
    "row6_no_entry_at_all": Overload((), None, UNKNOWN),
    "row7_enough_fresh_over_despite_missing": Overload(
        (("A", True, FRESH), ("B", True, FRESH)), LONG_AGO, OVER
    ),
}


@pytest.mark.parametrize("name", list(C1))
def test_ci_overflow_decision_c1_read_overload(name: str) -> None:
    case = C1[name]
    request = _request(case.hosts, case.since)
    assert read_overload(request.load, request) == case.answer


@pytest.mark.parametrize("name", list(C1))
def test_ci_overflow_decision_c1_through_decide(name: str) -> None:
    case = C1[name]
    assert decide(_request(case.hosts, case.since)).overload == case.answer


C2 = {
    "row1_complete_at_limit": (EnumOverflowRead.COMPLETE, 10, OVER),
    "row2_complete_below": (EnumOverflowRead.COMPLETE, 9, FREE),
    "row3_cut_below": (EnumOverflowRead.CUT, 9, UNKNOWN),
    "row4_cut_above": (EnumOverflowRead.CUT, 12, OVER),
    "row5_failed": (EnumOverflowRead.FAILED, None, UNKNOWN),
}


@pytest.mark.parametrize("name", list(C2))
def test_ci_overflow_decision_c2_read_held_up(name: str) -> None:
    read, count, answer = C2[name]
    request = _request(NONE_OVER, None, read=read, held=count)
    assert read_held_up(request.backlog, 10) == answer
    assert decide(request).held_up == answer


class Refusal(NamedTuple):
    ask: dict[str, Any]
    mode: EnumOverflowMode
    jobs: list[dict[str, str]]
    answer: EnumOverflowReason | None


OTHER_JOB = {**JOB, "repository": "example-org/beta"}
C3 = {
    "row1_listed_ordinary_on": Refusal({}, EnumOverflowMode.ON, [JOB], None),
    "row2_listed_ordinary_shadow": Refusal({}, EnumOverflowMode.SHADOW, [JOB], None),
    "row3_off": Refusal({}, EnumOverflowMode.OFF, [JOB], Reason.SWITCHED_OFF),
    "row4_key_listed_for_other_repository": Refusal(
        {}, EnumOverflowMode.ON, [OTHER_JOB], Reason.JOB_NOT_APPROVED
    ),
    "row5_merge_queue_run": Refusal(
        {"is_pull_request": False},
        EnumOverflowMode.ON,
        [JOB],
        Reason.TRIGGER_NOT_APPROVED,
    ),
    "row6_draft": Refusal(
        {"is_draft": True}, EnumOverflowMode.ON, [JOB], Reason.TRIGGER_NOT_APPROVED
    ),
}


@pytest.mark.parametrize("name", list(C3))
def test_ci_overflow_decision_c3_refuse_ask(name: str) -> None:
    case = C3[name]
    request = _request(
        TWO_OVER, LONG_AGO, ask=_ask(**case.ask), mode=case.mode, jobs=case.jobs
    )
    assert refuse_ask(request.ask, request.limits) == case.answer
    decided = decide(request)
    if case.answer is not None:
        assert (decided.goes, decided.reason) == (False, case.answer)


C4 = {
    (OVER, OVER): Reason.OVERLOADED_AND_HELD_UP,
    (OVER, FREE): Reason.MACHINES_OVERLOADED,
    (OVER, UNKNOWN): Reason.MACHINES_OVERLOADED,
    (FREE, OVER): Reason.RUNS_HELD_UP,
    (FREE, FREE): Reason.RUNNERS_FREE,
    (FREE, UNKNOWN): Reason.READING_UNKNOWN,
    (UNKNOWN, OVER): Reason.RUNS_HELD_UP,
    (UNKNOWN, FREE): Reason.READING_UNKNOWN,
    (UNKNOWN, UNKNOWN): Reason.READING_UNKNOWN,
}
LOADS: dict[EnumOverflowSignal, tuple[Hosts, datetime | None]] = {
    OVER: (TWO_OVER, LONG_AGO),
    FREE: (NONE_OVER, None),
    UNKNOWN: ((), None),
}
BACKLOGS: dict[EnumOverflowSignal, tuple[EnumOverflowRead, int | None]] = {
    OVER: (EnumOverflowRead.COMPLETE, 10),
    FREE: (EnumOverflowRead.COMPLETE, 0),
    UNKNOWN: (EnumOverflowRead.FAILED, None),
}


@pytest.mark.parametrize(("overload", "held_up"), list(C4))
def test_ci_overflow_decision_c4_choose_reason(
    overload: EnumOverflowSignal, held_up: EnumOverflowSignal
) -> None:
    expected = C4[(overload, held_up)]
    assert choose_reason(overload, held_up) == expected
    hosts, since = LOADS[overload]
    read, count = BACKLOGS[held_up]
    assert decide(_request(hosts, since, read=read, held=count)).reason == expected


class Joined(NamedTuple):
    hosts: Hosts
    since: datetime | None
    held: int
    runs_today: int
    mode: EnumOverflowMode
    goes: bool
    reason: EnumOverflowReason
    overload: EnumOverflowSignal


ON = EnumOverflowMode.ON
C5 = {
    "row1_overloaded": Joined(
        TWO_OVER, LONG_AGO, 0, 0, ON, True, Reason.MACHINES_OVERLOADED, OVER
    ),
    "row2_one_host_over": Joined(
        ONE_OVER, None, 0, 0, ON, False, Reason.RUNNERS_FREE, FREE
    ),
    "row3_no_reading": Joined(
        (), None, 0, 0, ON, False, Reason.READING_UNKNOWN, UNKNOWN
    ),
    "row4_day_limit_reached": Joined(
        TWO_OVER, LONG_AGO, 0, 5, ON, False, Reason.DAY_LIMIT, OVER
    ),
    "row5_shadow": Joined(
        TWO_OVER,
        LONG_AGO,
        0,
        4,
        EnumOverflowMode.SHADOW,
        False,
        Reason.SHADOW_ONLY,
        OVER,
    ),
    "row6_free_but_runs_held_up": Joined(
        NONE_OVER, None, 10, 4, ON, True, Reason.RUNS_HELD_UP, FREE
    ),
}


@pytest.mark.parametrize("name", list(C5))
def test_ci_overflow_decision_c5_decide(name: str) -> None:
    case = C5[name]
    request = _request(
        case.hosts,
        case.since,
        held=case.held,
        runs_today=case.runs_today,
        mode=case.mode,
    )
    decided = decide(request)
    assert (decided.goes, decided.reason) == (case.goes, case.reason)
    assert decided.overload == case.overload
    assert decided.held_up == (OVER if case.held >= 10 else FREE)
    assert decided.overtaxed_since == case.since
    assert decided.day_limit == 5
    assert str(decided.ask_id) == ASK_ID
    if case.goes:
        assert decided.job is not None
        assert decided.job.model_dump() == JOB
    handled = HandlerCiOverflowCompute().handle(request)
    assert isinstance(handled, ModelOverflowDecision)
    assert handled == decided


OLD_BASE_CHANGES: dict[str, dict[str, Any]] = {
    "another_ref": {"ref": "refs/pull/7/head"},
    "another_head_commit": {"head_commit": "c" * 40},
    "another_tested_commit": {"tested_commit": "d" * 40},
    "asked_long_before": {"asked_at": NOON - timedelta(days=40)},
    "another_run": {"workflow_run_id": 5, "workflow_run_attempt": 9},
}


@pytest.mark.parametrize("change", list(OLD_BASE_CHANGES))
@pytest.mark.parametrize("name", list(C5))
def test_old_base_same_answer(name: str, change: str) -> None:
    case = C5[name]
    answers = [
        decide(
            _request(
                case.hosts,
                case.since,
                held=case.held,
                runs_today=case.runs_today,
                mode=case.mode,
                ask=ask,
            )
        )
        for ask in (_ask(), _ask(**OLD_BASE_CHANGES[change]))
    ]
    assert answers[0] == answers[1]


def test_ci_overflow_decision_records_follow_the_declared_interface() -> None:
    """Field names and order of each record are those of code_interface.yaml."""
    declared = ModelCodeInterface.model_validate(
        yaml.safe_load(
            (Path(__file__).parent / "code_interface.yaml").read_text(encoding="utf-8")
        )
    )
    import omnimarket.models.ci_overflow as records

    assert files("omnimarket.nodes.node_ci_overflow_compute").is_dir()
    checked = 0
    for name in declared.names:
        if not name.name.startswith("ModelOverflow"):
            continue
        fields = [part.split(":")[0].strip() for part in name.signature.split(";")]
        assert list(getattr(records, name.name).model_fields) == fields, name.name
        checked += 1
    assert checked == 9
