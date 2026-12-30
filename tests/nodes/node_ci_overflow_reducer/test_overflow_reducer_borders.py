# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Borders and planted cases of each function of node_ci_overflow_reducer. Test values only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from tests.nodes.node_ci_overflow_reducer.support import (
    NOON,
    TESTED,
    N,
    R,
    ask,
    asked,
    at,
    backlog,
    backlog_read,
    busy_load,
    day,
    decided,
    host,
    host_reported,
    load,
    offer,
    record,
    report_read,
    seen,
    start_answered,
    state,
    time_passed,
)

pytestmark = pytest.mark.unit


def _pairs(hosts: Any) -> list[tuple[str, bool]]:
    return [(entry.host, entry.is_over) for entry in hosts]


# fold_host


def test_overflow_borders_host_keeps_only_the_newest_entry_of_a_host() -> None:
    newer = load(host("A", False, at(11, 59, 55)), host("A", True, at(11, 59, 40)))
    assert _pairs(N.fold_host(newer, host_reported("B"))) == [
        ("A", False),
        ("B", True),
    ]
    reversed_order = load(
        host("A", True, at(11, 59, 40)), host("A", False, at(11, 59, 55))
    )
    assert _pairs(N.fold_host(reversed_order, host_reported("B"))) == [
        ("A", False),
        ("B", True),
    ]


@pytest.mark.parametrize(("seconds", "kept"), [(60, True), (61, False)])
def test_overflow_borders_host_drops_an_entry_far_ahead(
    seconds: int, kept: bool
) -> None:
    ahead = NOON + timedelta(seconds=seconds)
    hosts = N.fold_host(load(host("C", True, ahead)), host_reported("A", 0.2))
    assert [entry.host for entry in hosts] == (["A", "C"] if kept else ["A"])


@pytest.mark.parametrize(
    ("offset", "taken"), [(-61, False), (-60, True), (60, True), (61, False)]
)
def test_overflow_borders_host_reading_age(offset: int, taken: bool) -> None:
    event = host_reported("A", seen_at=NOON + timedelta(seconds=offset))
    assert bool(N.fold_host(load(), event)) is taken


def test_overflow_borders_host_refuses_a_repeat_of_the_measurement() -> None:
    before = load(host("A", True, at(11, 59, 55)))
    again = host_reported("A", 0.2, seen_at=at(11, 59, 55))
    assert N.fold_host(before, again) == before.hosts


def test_overflow_borders_host_compares_the_measurement_of_an_emptied_load() -> None:
    before = load(measured={"A": at(11, 59, 58)})
    assert N.fold_host(before, host_reported("A", seen_at=at(11, 59, 57))) == ()


# fold_load


def test_overflow_borders_load_never_counts_a_host_that_is_no_member() -> None:
    before = load(host("Z", True))
    after = N.fold_load(before, host_reported("A"))
    assert after.overtaxed_since is None


def test_overflow_borders_load_takes_nothing_from_a_refused_reading() -> None:
    before = load(host("A", True, at(11, 59, 55)), judged=at(11, 59, 55))
    after = N.fold_load(before, host_reported("A", 0.2, seen_at=at(11, 59, 50)))
    assert after == before


@pytest.mark.parametrize(("when", "since"), [(NOON, NOON), (at(12, 0, 1), None)])
def test_overflow_borders_load_counts_a_host_up_to_the_reading_age(
    when: datetime, since: datetime | None
) -> None:
    before = load(host("A", True, at(11, 59, 0)))
    after = N.fold_load(before, host_reported("B", when=when))
    assert after.overtaxed_since == since


def test_overflow_borders_load_records_the_taken_event() -> None:
    after = N.fold_load(load(), host_reported("A", seen_at=at(12, 0, 30)))
    assert after.judged_at == NOON
    assert [(m.host, m.measured_at) for m in after.measured] == [("A", at(12, 0, 30))]


# roll_day


@pytest.mark.parametrize(
    "moment",
    [
        at(0, 0, 0),
        at(12, day=26),
        datetime(2026, 12, 28, 0, 30, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_overflow_borders_day_is_not_rolled(moment: datetime) -> None:
    today = day(runs=4, cost=9, closed=3)
    assert N.roll_day(today, moment) == today


# fold_asked


@pytest.mark.parametrize(("seconds", "taken"), [(60, 1), (61, 0)])
def test_overflow_borders_asked_a_question_from_the_future(
    seconds: int, taken: int
) -> None:
    question = ask(asked=NOON + timedelta(seconds=seconds))
    assert len(N.fold_asked(state(), asked(question))) == taken


def test_overflow_borders_asked_refuses_an_id_of_another_millisecond() -> None:
    question = ask()
    moved = question.model_copy(
        update={"asked_at": question.asked_at + timedelta(milliseconds=1)}
    )
    finer = question.model_copy(
        update={"asked_at": question.asked_at + timedelta(microseconds=1)}
    )
    assert N.fold_asked(state(), asked(moved)) == ()
    assert N.fold_asked(state(), asked(finer)) == ()


def test_overflow_borders_asked_never_moves_the_last_asked_time_back() -> None:
    before = record("asked", last_asked_at=at(12, 0, 5))
    assert N.fold_asked(state(before), asked(before.ask)) == (before,)


def test_overflow_borders_asked_orders_the_records() -> None:
    later, earlier = ask("q2", job_key="other"), ask(asked=at(11, 59, 0))
    records = N.fold_asked(state(record("asked", later)), asked(earlier))
    assert [item.ask.ask_id for item in records] == [earlier.ask_id, later.ask_id]


# fold_decided


@pytest.mark.parametrize(
    ("last", "phase"), [(at(11, 58, 30), "reserved"), (at(11, 58, 29), "stayed")]
)
def test_overflow_borders_decided_caller_gone(last: datetime, phase: str) -> None:
    item = record(question=ask(asked=at(11, 58, 10)), last_asked_at=last)
    assert N.fold_decided(item, offer(decided(item.ask))).phase.value == phase


@pytest.mark.parametrize(
    ("since", "phase"), [(at(11, 50), "reserved"), (at(11, 50, 1), "stayed")]
)
def test_overflow_borders_decided_hold_time(since: datetime, phase: str) -> None:
    item = record()
    event = decided(
        item.ask,
        what=R.ModelOverflowDecision(
            **{
                **decided(item.ask).decision.model_dump(),
                "overtaxed_since": since,
            }
        ),
    )
    result = N.fold_decided(item, offer(event, busy_load(since=since)))
    assert result.phase.value == phase


def test_overflow_borders_decided_needs_fresh_member_hosts() -> None:
    item = record()
    stale = load(
        host("A", True, at(11, 59, 55)),
        host("B", True, at(11, 58, 59)),
        since=at(11, 40),
    )
    stranger = load(
        host("A", True, at(11, 59, 55)),
        host("Z", True, at(11, 59, 55)),
        since=at(11, 40),
    )
    for held in (stale, stranger):
        result = N.fold_decided(item, offer(decided(item.ask), held))
        assert (result.phase.value, result.reason.value) == ("stayed", "runners_free")
        assert result.closed_at == NOON


# fold_start


@pytest.mark.parametrize("phase", ["asked", "started", "ended", "stayed"])
def test_overflow_borders_start_leaves_other_phases(phase: str) -> None:
    item = record(phase)
    assert N.fold_start(item, start_answered(item.ask, "refused")) == item


# fold_seen


def _see(item: Any, when: datetime = NOON, **run: Any) -> Any:
    return N.fold_seen(
        item, R.ModelOverflowSighting(run=seen(item.ask, **run), at=when)
    )


@pytest.mark.parametrize("phase", ["asked", "stayed", "accepted"])
def test_overflow_borders_seen_leaves_other_phases(phase: str) -> None:
    item = record(phase)
    assert _see(item, status="success") == item


def test_overflow_borders_seen_sets_the_running_time_once() -> None:
    item = record("running")
    result = _see(item, status="in_progress", minutes=9)
    assert (result.running_at, result.phase.value) == (item.running_at, "running")


def test_overflow_borders_seen_never_moves_running_back() -> None:
    assert _see(record("running"), status="queued").phase.value == "running"


# report_name and fold_report


def test_overflow_borders_report_name_differs_by_question_and_commit() -> None:
    first = N.report_name(record("ended"), 1)
    other = record("ended", ask("q2"))
    assert N.report_name(other, 1) != first
    assert "a" * 40 not in first
    assert TESTED in first


def test_overflow_borders_report_takes_the_name_from_a_cut_list() -> None:
    item = record("ended")
    names = ("noise", N.report_name(item, 1))
    result = N.fold_report(item, report_read(item.ask, names, False))
    assert result.phase.value == "accepted"


def test_overflow_borders_report_refuses_a_prefix_of_the_name() -> None:
    item = record("ended")
    names = (N.report_name(item, 1)[:-1], N.report_name(item, 1) + "0")
    result = N.fold_report(item, report_read(item.ask, names))
    assert (result.phase.value, result.reason.value) == ("gave_up", "no_report")


# fold_time


@pytest.mark.parametrize("phase", ["stayed", "accepted", "gave_up"])
def test_overflow_borders_time_leaves_closed_records(phase: str) -> None:
    item = record(phase)
    assert N.fold_time(item, time_passed(at(18))) == item


@pytest.mark.parametrize(
    "build",
    [
        lambda: record(question=ask(asked=at(11, 58, 0))),
        lambda: record("running", last_asked_at=at(11, 58, 30)),
        lambda: record(
            "running",
            reserved_at=at(11, 49),
            running_at=at(11, 50),
            last_asked_at=NOON,
        ),
    ],
    ids=["start_limit", "caller_gone", "finish_limit"],
)
def test_overflow_borders_time_exactly_at_a_limit_is_in_time(build: Any) -> None:
    item = build()
    assert N.fold_time(item, time_passed()) == item


def test_overflow_borders_time_counts_an_unseen_run_from_the_reservation() -> None:
    item = record("ended", reserved_at=at(11, 49, 59), last_asked_at=NOON)
    result = N.fold_time(item, time_passed())
    assert (result.phase.value, result.reason.value) == ("gave_up", "finish_too_late")


# is_due and is_kept


@pytest.mark.parametrize("phase", ["asked", "stayed", "accepted"])
def test_overflow_borders_due_is_false_without_a_possible_run(phase: str) -> None:
    assert N.is_due(record(phase), time_passed()) is False


@pytest.mark.parametrize("closed", [at(10, 59, 59), at(9)])
def test_overflow_borders_kept_is_false_past_the_keep_time(closed: datetime) -> None:
    ended = record("gave_up", reserved_at=at(8), closed_at=closed)
    ended = ended.model_copy(update={"own_run": seen(ended.ask, "success")})
    assert N.is_kept(ended, time_passed()) is False


# count_step


def _count(before: Any, after: Any, today: Any) -> Any:
    return N.count_step(
        today,
        R.ModelOverflowStep(before=before, after=after, micro_usd_per_minute=5000),
    )


def test_overflow_borders_count_adds_a_run_once() -> None:
    ended = record("ended")
    assert _count(ended, ended, day(runs=3, cost=7)) == day(runs=3, cost=7)
    running = record("running")
    assert _count(running, running, day(runs=3)) == day(runs=3)


def test_overflow_borders_count_takes_a_new_record_without_a_step() -> None:
    assert _count(None, record("asked"), day(runs=3)) == day(runs=3)


# reduce


def test_overflow_borders_reduce_a_host_report_is_no_change() -> None:
    result = N.reduce(state(), host_reported("C"))
    assert (result.reduced.changed, result.reduced.ask_id) == (False, None)
    assert (result.reduced.record, result.reduced.due) == (None, ())


def test_overflow_borders_reduce_the_floor_only_rises() -> None:
    old = record("stayed", ask(asked=at(10)), closed_at=at(10, 0, 1))
    result = N.reduce(state(old, floor=at(10, 30)), time_passed())
    assert (result.state.records, result.state.asked_floor) == ((), at(10, 30))


def test_overflow_borders_reduce_answers_with_the_rolled_day() -> None:
    item = record("running")
    result = N.reduce(
        state(item, today=day(runs=3)),
        backlog_read(ask("q9"), backlog(), when=at(0, day=28)),
    )
    assert result.state.today == result.reduced.today
    assert result.reduced.today.day.day == 28
    assert result.reduced.today.runs == 0
    assert result.reduced.changed is False
