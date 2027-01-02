# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Frozen checks of the test overflow decision (OMN-28667).

Every expected answer below is written out by hand from the design's rules. None is produced by
the node, and no answer may be changed to fit it. The file imports no other test file.

Each case is plain data. Two independent ways answer it: the node, and the reference rules in
this file, which work on that plain data and use nothing of the node. Both must give the frozen
answer. The sweeps at the end compare the two over every combination of a small invented world.

All names and numbers are made up: the node takes each limit from the request.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from typing import Any, NamedTuple

import pytest

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowRead,
    EnumOverflowReason,
    EnumOverflowSignal,
    ModelOverflowDecision,
    ModelOverflowDecisionRequest,
)
from omnimarket.nodes.node_ci_overflow_compute.handlers.handler_ci_overflow_compute import (
    HandlerCiOverflowCompute,
    choose_reason,
    decide,
    read_held_up,
    read_overload,
    refuse_ask,
)

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# The second way: the rules over plain data
# ---------------------------------------------------------------------------

GO_REASONS = ("MACHINES_OVERLOADED", "RUNS_HELD_UP", "OVERLOADED_AND_HELD_UP")

# Rows: overload. Columns: held up OVER, FREE, UNKNOWN.
REASON_GRID = {
    "OVER": (
        "OVERLOADED_AND_HELD_UP",
        "MACHINES_OVERLOADED",
        "MACHINES_OVERLOADED",
    ),
    "FREE": ("RUNS_HELD_UP", "RUNNERS_FREE", "READING_UNKNOWN"),
    "UNKNOWN": ("RUNS_HELD_UP", "READING_UNKNOWN", "READING_UNKNOWN"),
}
COLUMNS = ("OVER", "FREE", "UNKNOWN")

# (host, is over, age of the reading in seconds)
Entries = tuple[tuple[str, bool, int], ...]


def reference_overload(
    entries: Entries,
    runner_hosts: tuple[str, ...],
    min_hosts: int,
    hold: int,
    max_age: int,
    since_age: int | None,
) -> str:
    over = missing = 0
    for runner in runner_hosts:
        fresh = [hot for host, hot, age in entries if host == runner and age <= max_age]
        missing += not fresh
        over += any(fresh)
    if over >= min_hosts and since_age is not None and since_age >= hold:
        return "OVER"
    if missing and over + missing >= min_hosts:
        return "UNKNOWN"
    return "FREE"


def reference_held_up(read: str, count: int | None, limit: int) -> str:
    if count is None:
        return "UNKNOWN"
    if count >= limit:
        return "OVER"
    return {"COMPLETE": "FREE", "CUT": "UNKNOWN"}[read]


def reference_refusal(
    mode: str,
    listed: tuple[tuple[str, str], ...],
    wanted: tuple[str, str],
    is_pull_request: bool,
    is_draft: bool,
    is_same_repository: bool,
) -> str | None:
    matches = (
        ("SWITCHED_OFF", mode == "OFF"),
        ("JOB_NOT_APPROVED", wanted not in listed),
        (
            "TRIGGER_NOT_APPROVED",
            not is_pull_request or is_draft or not is_same_repository,
        ),
    )
    return next((reason for reason, matched in matches if matched), None)


def reference_reason(overload: str, held_up: str) -> str:
    return REASON_GRID[overload][COLUMNS.index(held_up)]


def reference_decision(
    refusal: str | None,
    overload: str,
    held_up: str,
    runs_today: int,
    day_limit: int,
    mode: str,
) -> tuple[bool, str]:
    if refusal is not None:
        return False, refusal
    reason = reference_reason(overload, held_up)
    if reason not in GO_REASONS:
        return False, reason
    if runs_today >= day_limit:
        return False, "DAY_LIMIT"
    if mode == "SHADOW":
        return False, "SHADOW_ONLY"
    return True, reason


# ---------------------------------------------------------------------------
# One world of plain data, turned into the node's request
# ---------------------------------------------------------------------------

NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)
REPOSITORY = "sample-org/quill"
JOB_KEY = "lint"


class World(NamedTuple):
    """One question. The defaults are the design's: three hosts, bar 2, hold 600, age 60."""

    entries: Entries = ()
    since_age: int | None = None
    runner_hosts: tuple[str, ...] = ("A", "B", "C")
    min_hosts: int = 2
    hold: int = 600
    max_age: int = 60
    read: str = "COMPLETE"
    count: int | None = 0
    held_limit: int = 10
    mode: str = "ON"
    listed: tuple[tuple[str, str], ...] = ((REPOSITORY, JOB_KEY),)
    wanted: tuple[str, str] = (REPOSITORY, JOB_KEY)
    is_pull_request: bool = True
    is_draft: bool = False
    is_same_repository: bool = True
    runs_today: int = 0
    day_limit: int = 5


def _job(repository: str, job_key: str, index: int) -> dict[str, str]:
    return {
        "repository": repository,
        "job_key": job_key,
        "workflow_file": f"outside-{index}.yml",
        "report_prefix": f"report-{index}",
    }


def _request(world: World) -> ModelOverflowDecisionRequest:
    since = world.since_age
    return ModelOverflowDecisionRequest.model_validate(
        {
            "ask": {
                "ask_id": "22222222-2222-2222-2222-222222222222",
                "repository": world.wanted[0],
                "job_key": world.wanted[1],
                "pull_request": 41,
                "workflow_run_id": 900,
                "workflow_run_attempt": 2,
                "asked_at": NOW,
                "is_pull_request": world.is_pull_request,
                "is_same_repository": world.is_same_repository,
                "is_draft": world.is_draft,
                "ref": "refs/pull/41/merge",
                "head_commit": "1" * 40,
                "tested_commit": "2" * 40,
            },
            "backlog": {
                "read": EnumOverflowRead[world.read],
                "held_up_runs": world.count,
            },
            "load": {
                "hosts": [
                    {
                        "host": host,
                        "is_over": hot,
                        "seen_at": NOW - timedelta(seconds=age),
                    }
                    for host, hot, age in world.entries
                ],
                "overtaxed_since": None
                if since is None
                else NOW - timedelta(seconds=since),
                "last_recovery_at": None,
            },
            "runs_today": world.runs_today,
            "limits": {
                "mode": EnumOverflowMode[world.mode],
                "jobs": [_job(*pair, index) for index, pair in enumerate(world.listed)],
                "runner_hosts": list(world.runner_hosts),
                "host_load_bar": 2.5,
                "host_pressure_bar": 40.0,
                "min_overloaded_hosts": world.min_hosts,
                "overload_hold_seconds": world.hold,
                "host_reading_max_age_seconds": world.max_age,
                "held_up_minutes": 7,
                "held_up_oldest_minutes": 21,
                "held_up_runs": world.held_limit,
                "outside_runs_per_day": world.day_limit,
                "start_limit_seconds": 100,
                "finish_limit_seconds": 500,
                "caller_gone_seconds": 80,
                "outside_lifetime_minutes": 1600,
                "look_every_seconds": 60,
                "price_micro_usd_per_minute": 4000,
                "cost_micro_usd_per_day": 1_000_000_000_000,
                "keep_minutes": 45,
                "workflow": {
                    "sleep_seconds": 15,
                    "question_limit_seconds": 10,
                    "limit_minutes": 30,
                    "stop_margin_minutes": 1,
                    "outside_limit_minutes": 20,
                },
            },
            "now": NOW,
        }
    )


def _overload_of(world: World) -> str:
    return reference_overload(
        world.entries,
        world.runner_hosts,
        world.min_hosts,
        world.hold,
        world.max_age,
        world.since_age,
    )


def _held_up_of(world: World) -> str:
    return reference_held_up(world.read, world.count, world.held_limit)


def _refusal_of(world: World) -> str | None:
    return reference_refusal(
        world.mode,
        world.listed,
        world.wanted,
        world.is_pull_request,
        world.is_draft,
        world.is_same_repository,
    )


def _decision_of(world: World) -> tuple[bool, str]:
    return reference_decision(
        _refusal_of(world),
        _overload_of(world),
        _held_up_of(world),
        world.runs_today,
        world.day_limit,
        world.mode,
    )


def _node_answer(answer: ModelOverflowDecision) -> tuple[bool, str]:
    return answer.goes, answer.reason.name


# ---------------------------------------------------------------------------
# C1: read_overload
# ---------------------------------------------------------------------------


def _fresh(*over: bool) -> Entries:
    """Hosts A, B, C in turn, each seen ten seconds ago."""
    return tuple((host, hot, 10) for host, hot in zip("ABC", over, strict=False))


TWO_OVER = _fresh(True, True, False)
ONE_OVER = _fresh(True, False, False)
NONE_OVER = _fresh(False, False, False)
FIVE = ("v", "w", "x", "y", "z")


def _five(since_age: int | None, entries: Entries) -> World:
    """The invented world: five hosts, bar 3, hold 900, age 45."""
    return World(entries, since_age, FIVE, min_hosts=3, hold=900, max_age=45)


C1: dict[str, tuple[World, str]] = {
    # the design's table
    "c1_row1": (World(TWO_OVER, 600), "OVER"),
    "c1_row2": (World(TWO_OVER, 599), "FREE"),
    "c1_row3": (World(ONE_OVER, None), "FREE"),
    "c1_row4": (
        World((("A", True, 10), ("B", True, 61), ("C", False, 10)), 1200),
        "UNKNOWN",
    ),
    "c1_row5": (World((("A", True, 10), ("C", False, 10)), 1200), "UNKNOWN"),
    "c1_row6": (World((), None), "UNKNOWN"),
    "c1_row7": (World(_fresh(True, True), 1200), "OVER"),
    # reading age, both sides
    "age_one_under_limit": (World((("A", True, 59), ("B", True, 59)), 700), "OVER"),
    "age_at_limit": (World((("A", True, 60), ("B", True, 60)), 700), "OVER"),
    "age_one_over_limit": (World((("A", True, 61), ("B", True, 61)), 700), "UNKNOWN"),
    "reading_after_now_is_fresh": (
        World((("A", True, -30), ("B", True, 10), ("C", False, 10)), 700),
        "OVER",
    ),
    # hold, both sides
    "hold_one_over": (World(TWO_OVER, 601), "OVER"),
    "hold_zero_since_now": (World(TWO_OVER, 0, hold=0), "OVER"),
    "hold_zero_without_since": (World(TWO_OVER, None, hold=0), "FREE"),
    "long_hold_without_since": (World(TWO_OVER, None), "FREE"),
    # number of over hosts against the bar, both sides
    "over_hosts_one_under_bar": (World(ONE_OVER, 700), "FREE"),
    "over_hosts_one_above_bar": (World(_fresh(True, True, True), 700), "OVER"),
    # missing hosts
    "none_missing_over_below_bar": (World(ONE_OVER, 700), "FREE"),
    "one_missing_over_plus_missing_at_bar": (
        World((("A", True, 10), ("B", False, 10)), 700),
        "UNKNOWN",
    ),
    "one_missing_over_plus_missing_under_bar": (
        World(_fresh(False, False), 700),
        "FREE",
    ),
    "enough_over_short_hold_one_missing": (World(_fresh(True, True), 599), "UNKNOWN"),
    "enough_over_short_hold_none_missing": (World(TWO_OVER, 599), "FREE"),
    # which entries vote
    "unlisted_host_does_not_vote": (
        World((("A", True, 10), ("Q", True, 10), ("C", False, 10)), 700),
        "UNKNOWN",
    ),
    "same_host_twice_counts_once": (
        World((("A", True, 10), ("A", True, 20), *NONE_OVER[1:]), 700),
        "FREE",
    ),
    "old_over_entry_beside_fresh_calm_one": (
        World(
            (("A", True, 90), ("A", False, 10), ("B", True, 10), ("C", False, 10)), 700
        ),
        "FREE",
    ),
    # invented: five hosts
    "five_three_over_at_hold": (
        _five(900, (("v", True, 45), ("w", True, 45), ("x", True, 45))),
        "OVER",
    ),
    "five_three_over_short_of_hold": (
        _five(899, (("v", True, 45), ("w", True, 45), ("x", True, 45))),
        "UNKNOWN",
    ),
    "five_two_over_one_missing": (
        _five(2000, (("v", True, 1), ("w", True, 1), ("x", False, 1), ("y", False, 1))),
        "UNKNOWN",
    ),
    "five_one_over_one_missing": (
        _five(
            2000, (("v", True, 1), ("w", False, 1), ("x", False, 1), ("y", False, 1))
        ),
        "FREE",
    ),
    "five_all_too_old": (
        _five(2000, tuple((host, True, 46) for host in FIVE)),
        "UNKNOWN",
    ),
}


@pytest.mark.parametrize("name", list(C1))
def test_frozen_c1_read_overload(name: str) -> None:
    world, expected = C1[name]
    request = _request(world)
    assert _overload_of(world) == expected
    assert read_overload(request.load, request).name == expected
    assert decide(request).overload.name == expected


@pytest.mark.parametrize("zone_hours", [-11, 5, 14])
def test_frozen_instants_are_compared_across_zones(zone_hours: int) -> None:
    request = _request(World((("A", True, 60), ("B", True, 60)), 600))
    zone = timezone(timedelta(hours=zone_hours))
    data = request.model_dump()
    for host in data["load"]["hosts"]:
        host["seen_at"] = host["seen_at"].astimezone(zone)
    data["load"]["overtaxed_since"] = data["load"]["overtaxed_since"].astimezone(zone)
    moved = ModelOverflowDecisionRequest.model_validate(data)
    assert read_overload(moved.load, moved) is EnumOverflowSignal.OVER


# ---------------------------------------------------------------------------
# C2: read_held_up
# ---------------------------------------------------------------------------

C2: dict[str, tuple[str, int | None, int, str]] = {
    "c2_row1": ("COMPLETE", 10, 10, "OVER"),
    "c2_row2": ("COMPLETE", 9, 10, "FREE"),
    "c2_row3": ("CUT", 9, 10, "UNKNOWN"),
    "c2_row4": ("CUT", 12, 10, "OVER"),
    "c2_row5": ("FAILED", None, 10, "UNKNOWN"),
    "complete_one_over": ("COMPLETE", 11, 10, "OVER"),
    "cut_at_limit": ("CUT", 10, 10, "OVER"),
    "cut_one_over": ("CUT", 11, 10, "OVER"),
    "limit_one_empty_complete": ("COMPLETE", 0, 1, "FREE"),
    "limit_one_empty_cut": ("CUT", 0, 1, "UNKNOWN"),
    "limit_one_single_run": ("COMPLETE", 1, 1, "OVER"),
    "failed_at_limit_one": ("FAILED", None, 1, "UNKNOWN"),
    "far_above": ("CUT", 300, 37, "OVER"),
}


@pytest.mark.parametrize("name", list(C2))
def test_frozen_c2_read_held_up(name: str) -> None:
    read, count, limit, expected = C2[name]
    request = _request(World(NONE_OVER, read=read, count=count, held_limit=limit))
    assert reference_held_up(read, count, limit) == expected
    assert read_held_up(request.backlog, limit).name == expected
    assert decide(request).held_up.name == expected


# ---------------------------------------------------------------------------
# C3: refuse_ask
# ---------------------------------------------------------------------------

OTHER = "sample-org/nib"
GOING = World(TWO_OVER, 700)

C3: dict[str, tuple[World, str | None]] = {
    "c3_row1": (GOING, None),
    "c3_row2": (GOING._replace(mode="SHADOW"), None),
    "c3_row3": (GOING._replace(mode="OFF"), "SWITCHED_OFF"),
    "c3_row4": (GOING._replace(listed=((OTHER, JOB_KEY),)), "JOB_NOT_APPROVED"),
    "c3_row5": (GOING._replace(is_pull_request=False), "TRIGGER_NOT_APPROVED"),
    "c3_row6": (GOING._replace(is_draft=True), "TRIGGER_NOT_APPROVED"),
    "other_repositorys_branch": (
        GOING._replace(is_same_repository=False),
        "TRIGGER_NOT_APPROVED",
    ),
    "repository_listed_for_another_key": (
        GOING._replace(listed=((REPOSITORY, "docs"),)),
        "JOB_NOT_APPROVED",
    ),
    "repository_and_key_listed_only_apart": (
        GOING._replace(listed=((REPOSITORY, "docs"), (OTHER, JOB_KEY))),
        "JOB_NOT_APPROVED",
    ),
    "nothing_listed": (GOING._replace(listed=()), "JOB_NOT_APPROVED"),
    "second_of_two_listed": (
        GOING._replace(listed=((OTHER, JOB_KEY), (REPOSITORY, JOB_KEY))),
        None,
    ),
    "off_before_every_other_refusal": (
        GOING._replace(mode="OFF", listed=(), is_draft=True, runs_today=9),
        "SWITCHED_OFF",
    ),
    "job_before_trigger": (
        GOING._replace(listed=(), is_draft=True),
        "JOB_NOT_APPROVED",
    ),
}


@pytest.mark.parametrize("name", list(C3))
def test_frozen_c3_refuse_ask(name: str) -> None:
    world, expected = C3[name]
    request = _request(world)
    assert _refusal_of(world) == expected
    refused = refuse_ask(request.ask, request.limits)
    assert (None if refused is None else refused.name) == expected
    if expected is not None:
        answer = decide(request)
        assert _node_answer(answer) == (False, expected)
        assert answer.job is None


# ---------------------------------------------------------------------------
# C4: choose_reason, all nine pairs
# ---------------------------------------------------------------------------

C4 = [
    ("OVER", "OVER", "OVERLOADED_AND_HELD_UP"),
    ("OVER", "FREE", "MACHINES_OVERLOADED"),
    ("OVER", "UNKNOWN", "MACHINES_OVERLOADED"),
    ("FREE", "OVER", "RUNS_HELD_UP"),
    ("FREE", "FREE", "RUNNERS_FREE"),
    ("FREE", "UNKNOWN", "READING_UNKNOWN"),
    ("UNKNOWN", "OVER", "RUNS_HELD_UP"),
    ("UNKNOWN", "FREE", "READING_UNKNOWN"),
    ("UNKNOWN", "UNKNOWN", "READING_UNKNOWN"),
]
LOAD_OF: dict[str, tuple[Entries, int | None]] = {
    "OVER": (TWO_OVER, 700),
    "FREE": (NONE_OVER, None),
    "UNKNOWN": ((), None),
}
BACKLOG_OF: dict[str, tuple[str, int | None]] = {
    "OVER": ("COMPLETE", 10),
    "FREE": ("COMPLETE", 0),
    "UNKNOWN": ("FAILED", None),
}


@pytest.mark.parametrize(("overload", "held_up", "expected"), C4)
def test_frozen_c4_choose_reason(overload: str, held_up: str, expected: str) -> None:
    assert reference_reason(overload, held_up) == expected
    chosen = choose_reason(EnumOverflowSignal[overload], EnumOverflowSignal[held_up])
    assert chosen.name == expected
    entries, since_age = LOAD_OF[overload]
    read, count = BACKLOG_OF[held_up]
    answer = decide(_request(World(entries, since_age, read=read, count=count)))
    assert _node_answer(answer) == (expected in GO_REASONS, expected)


# ---------------------------------------------------------------------------
# C5: decide
# ---------------------------------------------------------------------------

CALM = World(NONE_OVER)
HELD = CALM._replace(count=10)

C5: dict[str, tuple[World, bool, str]] = {
    "c5_row1": (GOING, True, "MACHINES_OVERLOADED"),
    "c5_row2": (World(ONE_OVER), False, "RUNNERS_FREE"),
    "c5_row3": (World(), False, "READING_UNKNOWN"),
    "c5_row4": (GOING._replace(runs_today=5), False, "DAY_LIMIT"),
    "c5_row5": (GOING._replace(runs_today=4, mode="SHADOW"), False, "SHADOW_ONLY"),
    "c5_row6": (HELD._replace(runs_today=4), True, "RUNS_HELD_UP"),
    "day_limit_one_under": (GOING._replace(runs_today=4), True, "MACHINES_OVERLOADED"),
    "day_limit_one_over": (GOING._replace(runs_today=6), False, "DAY_LIMIT"),
    "day_limit_zero": (GOING._replace(day_limit=0), False, "DAY_LIMIT"),
    "day_limit_one_unused": (
        GOING._replace(day_limit=1),
        True,
        "MACHINES_OVERLOADED",
    ),
    "day_limit_one_used": (
        GOING._replace(day_limit=1, runs_today=1),
        False,
        "DAY_LIMIT",
    ),
    "day_limit_before_shadow": (
        GOING._replace(runs_today=5, mode="SHADOW"),
        False,
        "DAY_LIMIT",
    ),
    "held_up_day_limit": (HELD._replace(runs_today=5), False, "DAY_LIMIT"),
    "free_is_not_hidden_by_used_day": (
        CALM._replace(runs_today=5, mode="SHADOW"),
        False,
        "RUNNERS_FREE",
    ),
    "unread_is_not_hidden_by_used_day": (
        World(runs_today=5, mode="SHADOW"),
        False,
        "READING_UNKNOWN",
    ),
    "trigger_before_day_limit_and_shadow": (
        GOING._replace(is_draft=True, runs_today=5, mode="SHADOW"),
        False,
        "TRIGGER_NOT_APPROVED",
    ),
    "both_signals": (GOING._replace(count=10), True, "OVERLOADED_AND_HELD_UP"),
    "both_signals_shadow": (
        GOING._replace(count=10, mode="SHADOW"),
        False,
        "SHADOW_ONLY",
    ),
    "cut_list_over_limit_with_no_hosts": (
        World(read="CUT", count=15),
        True,
        "RUNS_HELD_UP",
    ),
    "cut_list_under_limit_with_calm_hosts": (
        CALM._replace(read="CUT", count=3),
        False,
        "READING_UNKNOWN",
    ),
}


@pytest.mark.parametrize("name", list(C5))
def test_frozen_c5_decide(name: str) -> None:
    world, goes, reason = C5[name]
    request = _request(world)
    assert _decision_of(world) == (goes, reason)
    answer = decide(request)
    assert _node_answer(answer) == (goes, reason)
    # both signals and the begin of the overload are in every answer
    assert answer.overload.name == _overload_of(world)
    assert answer.held_up.name == _held_up_of(world)
    assert answer.overtaxed_since == request.load.overtaxed_since
    assert answer.day_limit == world.day_limit
    assert answer.ask_id == request.ask.ask_id
    if goes:
        assert answer.job is not None
        assert answer.job.model_dump() == _job(*world.wanted, 0)
    else:
        assert answer.job is None
    assert HandlerCiOverflowCompute().handle(request) == answer


@pytest.mark.parametrize(
    "change", [{"is_draft": True}, {"mode": "OFF"}], ids=["draft", "off"]
)
def test_frozen_refusal_keeps_both_signals(change: dict[str, Any]) -> None:
    request = _request(GOING._replace(count=10, **change))
    answer = decide(request)
    assert (answer.overload.name, answer.held_up.name) == ("OVER", "OVER")
    assert answer.overtaxed_since == NOW - timedelta(seconds=700)
    assert answer.job is None


def test_frozen_the_job_given_is_the_one_of_this_repository_and_key() -> None:
    listed = ((OTHER, JOB_KEY), (REPOSITORY, "docs"), (REPOSITORY, JOB_KEY))
    answer = decide(_request(GOING._replace(listed=listed)))
    assert answer.job is not None
    assert answer.job.model_dump() == _job(REPOSITORY, JOB_KEY, 2)
    assert answer.reason is EnumOverflowReason.MACHINES_OVERLOADED


# ---------------------------------------------------------------------------
# Sweeps: the two ways agree on every combination of an invented world
# ---------------------------------------------------------------------------

# Per host: no entry, or (over, age) around the age limit of 45.
HOST_STATES: tuple[tuple[bool, int] | None, ...] = (
    None,
    (True, 45),
    (True, 46),
    (False, 45),
    (False, 46),
)


@pytest.mark.parametrize("min_hosts", [1, 2, 3, 4])
def test_frozen_sweep_overload(min_hosts: int) -> None:
    hosts = ("v", "w", "x", "y")
    seen: set[str] = set()
    for states, since_age in product(
        product(HOST_STATES, repeat=len(hosts)), (None, 899, 900, 901)
    ):
        entries = tuple(
            (host, *state)
            for host, state in zip(hosts, states, strict=True)
            if state is not None
        )
        world = World(entries, since_age, hosts, min_hosts, hold=900, max_age=45)
        request = _request(world)
        expected = _overload_of(world)
        assert read_overload(request.load, request).name == expected, world
        seen.add(expected)
    assert seen == set(COLUMNS)


def test_frozen_sweep_held_up() -> None:
    for read, count, limit in product(("COMPLETE", "CUT"), range(7), range(1, 6)):
        request = _request(World(read=read, count=count, held_limit=limit))
        expected = reference_held_up(read, count, limit)
        assert read_held_up(request.backlog, limit).name == expected


def test_frozen_sweep_decide() -> None:
    reasons: set[str] = set()
    for overload, held_up, mode, listed, pull, draft, same, runs, limit in product(
        COLUMNS,
        COLUMNS,
        ("OFF", "SHADOW", "ON"),
        (True, False),
        (True, False),
        (True, False),
        (True, False),
        (0, 1, 2, 3),
        (0, 2),
    ):
        entries, since_age = LOAD_OF[overload]
        read, count = BACKLOG_OF[held_up]
        world = World(
            entries,
            since_age,
            read=read,
            count=count,
            mode=mode,
            listed=((REPOSITORY, JOB_KEY),) if listed else (),
            is_pull_request=pull,
            is_draft=draft,
            is_same_repository=same,
            runs_today=runs,
            day_limit=limit,
        )
        expected = _decision_of(world)
        assert _node_answer(decide(_request(world))) == expected, world
        reasons.add(expected[1])
    assert reasons == {
        "SWITCHED_OFF",
        "JOB_NOT_APPROVED",
        "TRIGGER_NOT_APPROVED",
        "RUNNERS_FREE",
        "READING_UNKNOWN",
        "DAY_LIMIT",
        "SHADOW_ONLY",
        *GO_REASONS,
    }
