# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Visible checks of node_ci_overflow_reducer: the rows of R1 to R13 as amended (rules.yaml).

Every expected answer is copied from the rules by hand. Every number is a TEST VALUE. Where the
amendment changed a row of the design, the row below carries the new answer.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import uuid4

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
    decision,
    host,
    host_reported,
    job,
    load,
    now_is,
    offer,
    only,
    record,
    report_read,
    runs_seen,
    seen,
    start_answered,
    state,
    terms,
    time_passed,
)

pytestmark = pytest.mark.unit


# --- R1 fold_host ---------------------------------------------------------------------------

R1: dict[str, tuple[Callable[[], Any], Callable[[], Any], Any]] = {
    "load_at_bar_is_over": (
        lambda: load(),
        lambda: host_reported("A", 1.5, pressure=10.0),
        ("A", True),
    ),
    "pressure_alone_is_over": (
        lambda: load(),
        lambda: host_reported("A", 0.8, pressure=94.0),
        ("A", True),
    ),
    "no_pressure_bar": (
        lambda: load(used=terms(pressure_bar=None)),
        lambda: host_reported("A", 0.8, pressure=94.0, used=terms(pressure_bar=None)),
        ("A", False),
    ),
    "no_pressure_value": (
        lambda: load(),
        lambda: host_reported("A", 0.8),
        ("A", False),
    ),
}


@pytest.mark.parametrize("name", list(R1))
def test_overflow_state_rules_r1_bars(name: str) -> None:
    before, event, expected = R1[name]
    hosts = N.fold_host(before(), event())
    assert [(entry.host, entry.is_over) for entry in hosts] == [expected]


def test_overflow_state_rules_r1_an_older_reading_does_not_overwrite() -> None:
    before = load(host("A", True, at(12, 0, 5)))
    hosts = N.fold_host(before, host_reported("A", 0.2, seen_at=at(12)))
    assert hosts == before.hosts


def test_overflow_state_rules_r1_other_hosts_stay_and_names_are_sorted() -> None:
    before = load(host("B", True, at(11, 59, 55)))
    hosts = N.fold_host(before, host_reported("A", 0.2))
    assert [(entry.host, entry.is_over) for entry in hosts] == [
        ("A", False),
        ("B", True),
    ]
    assert hosts[1] == before.hosts[0]


def test_overflow_state_rules_r1_a_reading_far_ahead_is_refused() -> None:
    assert N.fold_host(load(), host_reported("A", seen_at=at(12, 5))) == ()


def test_overflow_state_rules_r1_stores_the_host_time_and_the_freshness_time() -> None:
    ahead = N.fold_host(load(), host_reported("A", seen_at=at(12, 0, 30)))[0]
    assert (ahead.measured_at, ahead.seen_at) == (at(12, 0, 30), NOON)
    behind = N.fold_host(load(), host_reported("A", seen_at=at(11, 59, 30)))[0]
    assert (behind.measured_at, behind.seen_at) == (at(11, 59, 30), at(11, 59, 30))


# --- R2 fold_load ---------------------------------------------------------------------------

R2: dict[str, tuple[Callable[[], Any], str, float, Any, Any]] = {
    "second_host_starts_the_time": (
        lambda: load(host("A", True, at(11, 59, 55))),
        "B",
        2.0,
        NOON,
        None,
    ),
    "still_enough_keeps_the_start": (
        lambda: load(
            host("A", True, at(11, 59, 55)),
            host("B", True, at(11, 59, 55)),
            since=at(11, 50),
        ),
        "A",
        2.0,
        at(11, 50),
        None,
    ),
    "recovery_is_written": (
        lambda: load(
            host("A", True, at(11, 59, 55)),
            host("B", True, at(11, 59, 55)),
            since=at(11, 50),
        ),
        "B",
        0.2,
        None,
        NOON,
    ),
    "a_silence_starts_anew": (
        lambda: load(
            host("A", True, at(11, 59, 45)),
            host("B", True, at(11, 58, 50)),
            since=at(11, 40),
        ),
        "B",
        2.0,
        NOON,
        None,
    ),
    "one_fresh_host_is_not_enough": (
        lambda: load(
            host("A", True, at(11, 30)), host("B", True, at(11, 30)), since=at(11, 20)
        ),
        "A",
        2.0,
        None,
        NOON,
    ),
    "nothing_overtaxed_writes_no_recovery": (
        lambda: load(host("A", True, at(11, 59, 55))),
        "A",
        0.2,
        None,
        None,
    ),
}


@pytest.mark.parametrize("name", list(R2))
def test_overflow_state_rules_r2(name: str) -> None:
    before, who, per_core, since, recovery = R2[name]
    after = N.fold_load(before(), host_reported(who, per_core))
    assert (after.overtaxed_since, after.last_recovery_at) == (since, recovery)


def test_overflow_state_rules_r2_a_host_that_is_no_member_does_not_count() -> None:
    before = load(host("A", True))
    after = N.fold_load(before, host_reported("Z"))
    assert after.overtaxed_since is None


def test_overflow_state_rules_r2_an_earlier_event_changes_nothing() -> None:
    before = load(host("A", True, at(11, 59, 55)), judged=NOON)
    after = N.fold_load(before, host_reported("B", when=at(11, 59, 59)))
    assert after == before


def test_overflow_state_rules_r2_other_terms_empty_the_load_first() -> None:
    before = busy_load(judged=at(11, 59, 55))
    wider = terms(runner_hosts=("A", "B", "C", "D"))
    after = N.fold_load(before, host_reported("C", used=wider))
    assert [entry.host for entry in after.hosts] == ["C"]
    assert after.overtaxed_since is None
    assert after.terms == wider
    assert after.judged_at == NOON
    assert {entry.host for entry in after.measured} == {"A", "B", "C"}


# --- R3 roll_day ----------------------------------------------------------------------------

R3: dict[str, tuple[dict[str, Any], Any, dict[str, Any]]] = {
    "same_day_last_second": ({"runs": 5}, at(23, 59, 59), {"runs": 5}),
    "next_day_resets": (
        {"runs": 5, "cost": 90000, "closed": 7},
        at(0, day=28),
        {"on": date(2026, 12, 28)},
    ),
    "earlier_day_never_goes_back": (
        {"runs": 2, "on": date(2026, 12, 28)},
        at(23, 59, 58),
        {"runs": 2, "on": date(2026, 12, 28)},
    ),
    "several_days_later": ({"runs": 5}, at(12, day=30), {"on": date(2026, 12, 30)}),
    "empty_same_day": ({"runs": 0}, NOON, {"runs": 0}),
}


@pytest.mark.parametrize("name", list(R3))
def test_overflow_state_rules_r3_roll_day(name: str) -> None:
    today, moment, expected = R3[name]
    assert N.roll_day(day(**today), moment) == day(**expected)


# --- R4 fold_asked --------------------------------------------------------------------------


def _folded(before: Any, question: Any, when: Any = NOON) -> Any:
    return N.fold_asked(before, asked(question, when))


def test_overflow_state_rules_r4_a_new_question_is_asked() -> None:
    question = ask()
    item = only(_folded(state(), question), question)
    now_is(item, "asked")
    assert (item.ask, item.asked_from, item.last_asked_at) == (
        question,
        question.asked_at,
        NOON,
    )


def test_overflow_state_rules_r4_a_repeat_moves_only_the_last_asked_time() -> None:
    question = ask()
    before = record("running", question)
    item = only(_folded(state(before), question), question)
    assert item == before.model_copy(update={"last_asked_at": NOON})


def test_overflow_state_rules_r4_a_newer_workflow_run_supersedes() -> None:
    old, new = ask(run=100), ask("q2", run=101)
    after = _folded(state(record("running", old)), new)
    now_is(only(after, old), "gave_up", "superseded")
    assert only(after, old).closed_at == NOON
    now_is(only(after, new), "asked")


def test_overflow_state_rules_r4_another_job_is_left_alone() -> None:
    old = ask(run=100)
    new = ask("q2", run=101, job_key="other")
    before = record("running", old)
    after = _folded(state(before), new)
    assert only(after, old) == before
    now_is(only(after, new), "asked")


def test_overflow_state_rules_r4_a_late_older_run_is_superseded() -> None:
    newer, older = ask("q2", run=101), ask(run=100)
    before = record("running", newer)
    after = _folded(state(before), older)
    assert only(after, newer) == before
    now_is(only(after, older), "stayed", "superseded")


def test_overflow_state_rules_r4_a_closed_question_is_left_alone() -> None:
    old, new = ask(run=100), ask("q2", run=101)
    before = record("accepted", old)
    after = _folded(state(before), new)
    assert only(after, old) == before
    now_is(only(after, new), "asked")


def test_overflow_state_rules_r4_an_open_asked_record_is_closed_as_stayed() -> None:
    old, new = ask(run=100), ask("q2", run=101)
    after = _folded(state(record("asked", old)), new)
    now_is(only(after, old), "stayed", "superseded")


def test_overflow_state_rules_r4_an_old_question_stays() -> None:
    question = ask(asked=at(11, 57, 59))
    item = only(_folded(state(), question), question)
    now_is(item, "stayed", "no_decision")
    assert item.closed_at == NOON


def test_overflow_state_rules_r4_other_content_under_a_known_id_changes_nothing() -> (
    None
):
    question = ask()
    before = state(record("asked", question))
    other = question.model_copy(update={"pull_request": 8})
    assert N.fold_asked(before, asked(other)) == before.records


def test_overflow_state_rules_r4_an_id_of_another_version_is_never_taken() -> None:
    question = ask().model_copy(update={"ask_id": uuid4()})
    assert _folded(state(), question) == ()


def test_overflow_state_rules_r4_a_question_at_the_floor_is_never_taken() -> None:
    question = ask()
    assert _folded(state(floor=question.asked_at), question) == ()


# --- R5 fold_decided ------------------------------------------------------------------------


def _decide(
    item: Any,
    *,
    used: int = 4,
    held: Any = None,
    what: Any = None,
    today: Any = None,
    when: Any = NOON,
    **routed: Any,
) -> Any:
    today = today or day(runs=used)
    event = decided(item.ask, when, what, **routed)
    return N.fold_decided(item, offer(event, held, today))


def test_overflow_state_rules_r5_a_place_left_reserves() -> None:
    item = _decide(record())
    now_is(item, "reserved")
    assert item.reserved_at == NOON
    assert item.reserved_on == date(2026, 12, 27)
    assert item.expires_at == NOON + timedelta(seconds=120)
    assert item.decision == decision(item.ask)


def test_overflow_state_rules_r5_no_place_left() -> None:
    now_is(_decide(record(), used=5), "stayed", "day_limit")


R5_RECOVERED: dict[str, Callable[[], Any]] = {
    "recovered": lambda: busy_load(since=None),
    "recovered_and_started_again": lambda: busy_load(since=at(11, 59, 59)),
}


@pytest.mark.parametrize("name", list(R5_RECOVERED))
def test_overflow_state_rules_r5_the_overload_of_the_decision_is_gone(
    name: str,
) -> None:
    item = _decide(record(), held=R5_RECOVERED[name]())
    now_is(item, "stayed", "runners_free")


def test_overflow_state_rules_r5_held_up_runs_need_no_overload() -> None:
    what = decision(ask(), reason="runs_held_up", since=None)
    now_is(_decide(record(), held=busy_load(since=None), what=what), "reserved")


def test_overflow_state_rules_r5_a_caller_that_left() -> None:
    item = record(question=ask(asked=at(11, 58, 10)), last_asked_at=at(11, 58, 29))
    now_is(_decide(item), "stayed", "caller_gone")


@pytest.mark.parametrize("phase", ["reserved", "stayed"])
def test_overflow_state_rules_r5_only_an_asked_record_changes(phase: str) -> None:
    item = record(phase)
    assert _decide(item, used=3) == item


def test_overflow_state_rules_r5_the_day_of_the_commit_is_used() -> None:
    question = ask(asked=at(23, 59, 50))
    item = record(question=question, last_asked_at=at(23, 59, 50))
    held = load(
        host("A", True, at(23, 59, 55)),
        host("B", True, at(23, 59, 55)),
        since=at(11, 40),
    )
    result = _decide(
        item, held=held, today=day(on=date(2026, 12, 28)), when=at(23, 59, 59)
    )
    now_is(result, "reserved")
    assert result.reserved_on == date(2026, 12, 28)


R5_JOBS: dict[str, Callable[[], Any]] = {
    "goes_without_a_job": lambda: None,
    "job_of_another_repository": lambda: job(repository="example-org/beta"),
    "job_of_another_key": lambda: job(job_key="other"),
}


@pytest.mark.parametrize("name", list(R5_JOBS))
def test_overflow_state_rules_r5_a_decision_without_the_questions_job(
    name: str,
) -> None:
    what = decision(ask(), with_job=R5_JOBS[name]())
    now_is(_decide(record(), what=what), "stayed", "no_decision")


def test_overflow_state_rules_r5_a_decision_that_stays_keeps_its_reason() -> None:
    what = decision(ask(), goes=False, reason="runners_free")
    now_is(_decide(record(), what=what), "stayed", "runners_free")


@pytest.mark.parametrize(
    ("asked_at", "phase", "reason"),
    [
        (at(11, 58, 0), "reserved", None),
        (at(11, 57, 59), "stayed", "no_decision"),
    ],
)
def test_overflow_state_rules_r5_the_start_limit_of_a_decision(
    asked_at: Any, phase: str, reason: str | None
) -> None:
    now_is(_decide(record(question=ask(asked=asked_at))), phase, reason)


@pytest.mark.parametrize(
    ("mode", "reason"), [("off", "switched_off"), ("shadow", "shadow_only")]
)
def test_overflow_state_rules_r5_the_routed_switch(mode: str, reason: str) -> None:
    item = _decide(record(), mode=R.EnumOverflowMode(mode))
    now_is(item, "stayed", reason)


def test_overflow_state_rules_r5_a_record_without_backlog_waits() -> None:
    item = record(backlog=None)
    assert _decide(item) == item


def test_overflow_state_rules_r5_other_terms_than_the_loads() -> None:
    item = _decide(record(), terms=terms(load_bar=1.6))
    now_is(item, "stayed", "runners_free")


# --- R6 fold_start --------------------------------------------------------------------------

R6: dict[str, tuple[str, str, str, str | None]] = {
    "accepted": ("reserved", "accepted", "started", None),
    "unknown": ("reserved", "unknown", "started", None),
    "refused": ("reserved", "refused", "gave_up", "start_refused"),
}


@pytest.mark.parametrize("name", list(R6))
def test_overflow_state_rules_r6_fold_start(name: str) -> None:
    phase, start, expected, reason = R6[name]
    question = ask()
    result = N.fold_start(record(phase, question), start_answered(question, start))
    now_is(result, expected, reason)


@pytest.mark.parametrize(
    ("phase", "start", "reason"),
    [("running", "unknown", None), ("gave_up", "refused", "start_too_late")],
)
def test_overflow_state_rules_r6_only_a_reserved_record_changes(
    phase: str, start: str, reason: str | None
) -> None:
    question = ask()
    item = record(phase, question, reason=reason)
    assert N.fold_start(item, start_answered(question, start)) == item


# --- R7 fold_seen ---------------------------------------------------------------------------


def _see(item: Any, when: Any = NOON, **run: Any) -> Any:
    sighting = R.ModelOverflowSighting(run=seen(item.ask, **run), at=when)
    return N.fold_seen(item, sighting)


def test_overflow_state_rules_r7_a_running_run() -> None:
    result = _see(record("reserved"), status="in_progress")
    now_is(result, "running")
    assert result.running_at == NOON
    assert result.own_run.run_id == 7


def test_overflow_state_rules_r7_a_failed_outside_run_has_ended() -> None:
    now_is(_see(record("running"), status="failure"), "ended")


@pytest.mark.parametrize(
    "run", [{"status": "queued"}, {"status": "success", "run_id": 8}]
)
def test_overflow_state_rules_r7_late_or_other_runs_change_nothing(
    run: dict[str, Any],
) -> None:
    item = record("running")
    assert _see(item, **run) == item


def test_overflow_state_rules_r7_a_given_up_record_takes_over_its_run() -> None:
    result = _see(record("gave_up", reason="start_too_late"), status="success")
    now_is(result, "gave_up", "start_too_late")
    assert result.own_run.status == R.EnumOverflowRunStatus("success")


def test_overflow_state_rules_r7_an_ended_own_run_never_changes() -> None:
    item = record("gave_up")
    ended = item.model_copy(update={"own_run": seen(item.ask, "success")})
    assert _see(ended, status="in_progress") == ended


def test_overflow_state_rules_r7_no_result() -> None:
    now_is(_see(record("started"), status="no_result"), "gave_up", "no_result")


def test_overflow_state_rules_r7_a_second_attempt_does_not_count() -> None:
    item = record("started")
    assert _see(item, status="success", attempt=2) == item


@pytest.mark.parametrize(
    "run",
    [
        {"repository": "example-org/beta"},
        {"workflow_path": ".github/workflows/other.yml"},
        {"event": "pull_request"},
        {"head_commit": "c" * 40},
        {"repository": None},
        {"workflow_path": None},
        {"event": None},
        {"head_commit": None},
    ],
    ids=lambda run: "-".join(f"{key}={value}"[:30] for key, value in run.items()),
)
def test_overflow_state_rules_r7_a_run_that_is_not_the_approved_jobs(
    run: dict[str, Any],
) -> None:
    item = record("started")
    assert _see(item, status="success", **run) == item


def test_overflow_state_rules_r7_the_path_may_carry_a_ref() -> None:
    path = ".github/workflows/outside-unit.yml@refs/heads/main"
    now_is(_see(record("started"), status="in_progress", workflow_path=path), "running")


# --- R8 fold_report -------------------------------------------------------------------------


def _report(item: Any, names: tuple[str, ...], complete: bool = True) -> Any:
    return N.fold_report(item, report_read(item.ask, names, complete))


def _ended(status: str = "success") -> Any:
    item = record("ended")
    return item.model_copy(update={"own_run": seen(item.ask, status)})


@pytest.mark.parametrize("status", ["success", "failure"])
def test_overflow_state_rules_r8_the_expected_name(status: str) -> None:
    item = _ended(status)
    now_is(_report(item, (N.report_name(item, 1),)), "accepted")


def test_overflow_state_rules_r8_the_name_carries_commit_question_and_attempt() -> None:
    item = _ended()
    first = N.report_name(item, 1)
    assert first.startswith("unit-report-")
    assert TESTED in first
    assert str(item.ask.ask_id) in first
    assert first != N.report_name(item, 2)
    assert first != f"unit-report-{TESTED}-{item.ask.ask_id}"


R8_GAVE_UP: dict[str, Callable[[Any], tuple[str, ...]]] = {
    "another_commit": lambda item: (N.report_name(item, 1).replace(TESTED, "c" * 40),),
    "second_attempt_only": lambda item: (N.report_name(item, 2),),
    "no_report": lambda _: (),
}


@pytest.mark.parametrize("name", list(R8_GAVE_UP))
def test_overflow_state_rules_r8_a_complete_list_without_it(name: str) -> None:
    item = _ended("failure")
    result = _report(item, R8_GAVE_UP[name](item))
    now_is(result, "gave_up", "no_report")


def test_overflow_state_rules_r8_a_cut_list_is_asked_again() -> None:
    item = _ended()
    assert _report(item, (), complete=False) == item


def test_overflow_state_rules_r8_only_an_ended_record_changes() -> None:
    item = record("gave_up")
    assert _report(item, (N.report_name(item, 1),)) == item


def test_overflow_state_rules_r8_only_its_own_run() -> None:
    item = _ended()
    event = report_read(item.ask, (N.report_name(item, 1),), run_id=8)
    assert N.fold_report(item, event) == item


# --- R9 fold_time ---------------------------------------------------------------------------

R9: dict[str, tuple[Callable[[], Any], str | None, str | None]] = {
    "asked_too_long": (
        lambda: record(question=ask(asked=at(11, 57, 59))),
        "stayed",
        "no_decision",
    ),
    "started_at_the_expiry": (
        lambda: record("started", reserved_at=at(11, 58, 0)),
        None,
        None,
    ),
    "started_after_the_expiry": (
        lambda: record("started", reserved_at=at(11, 57, 59)),
        "gave_up",
        "start_too_late",
    ),
    "running_too_long": (
        lambda: record("running", reserved_at=at(11, 49), running_at=at(11, 49, 59)),
        "gave_up",
        "finish_too_late",
    ),
    "running_is_not_bound_by_the_start_limit": (
        lambda: record("running", reserved_at=at(11, 54), running_at=at(11, 55)),
        None,
        None,
    ),
    "running_caller_gone": (
        lambda: record("running", running_at=at(11, 59), last_asked_at=at(11, 58, 29)),
        "gave_up",
        "caller_gone",
    ),
    "accepted_stays": (
        lambda: record("accepted", reserved_at=at(11, 59, day=26)),
        None,
        None,
    ),
}


@pytest.mark.parametrize("name", list(R9))
def test_overflow_state_rules_r9_fold_time(name: str) -> None:
    build, phase, reason = R9[name]
    item = build()
    result = N.fold_time(item, time_passed())
    if phase is None:
        assert result == item
    else:
        now_is(result, phase, reason)
        assert result.closed_at == NOON


# --- R10 is_due and R11 is_kept -------------------------------------------------------------


def _given_up(reserved_at: Any, reason: str = "start_too_late", **run: Any) -> Any:
    item = record("gave_up", reason=reason, reserved_at=reserved_at)
    if run:
        item = item.model_copy(update={"own_run": seen(item.ask, **run)})
    return item


R10: dict[str, tuple[Callable[[], Any], bool]] = {
    "running": (lambda: record("running"), True),
    "gave_up_run_in_progress": (
        lambda: _given_up(at(11, 40), "finish_too_late", status="in_progress"),
        True,
    ),
    "gave_up_no_run_known": (lambda: _given_up(at(11, 29)), True),
    "gave_up_at_the_lifetime": (lambda: _given_up(at(11, 0, day=26)), True),
    "gave_up_past_the_lifetime": (lambda: _given_up(at(10, 59, day=26)), False),
    "gave_up_run_ended": (
        lambda: _given_up(at(11, 40), "no_report", status="success"),
        False,
    ),
    "gave_up_start_refused": (
        lambda: _given_up(at(11, 40), "start_refused"),
        False,
    ),
    "accepted": (lambda: record("accepted"), False),
}


@pytest.mark.parametrize("name", list(R10))
def test_overflow_state_rules_r10_is_due(name: str) -> None:
    build, expected = R10[name]
    assert N.is_due(build(), time_passed()) is expected


R11: dict[str, tuple[Callable[[], Any], bool]] = {
    "closed_past_the_keep_time": (
        lambda: record("stayed", closed_at=at(10, 59, 59)),
        False,
    ),
    "closed_at_the_keep_time": (
        lambda: record("stayed", closed_at=at(11, 0, 0)),
        True,
    ),
    "open_and_old": (
        lambda: record("running", question=ask(asked=at(9))),
        True,
    ),
    "open_without_a_start": (
        lambda: record("asked", question=ask(asked=at(9))),
        True,
    ),
    "due_and_closed_long_ago": (
        lambda: record("gave_up", reserved_at=at(9), closed_at=at(9, 5)).model_copy(
            update={"own_run": seen(ask(), "in_progress")}
        ),
        True,
    ),
    "asked_long_ago_closed_lately": (
        lambda: record("stayed", question=ask(asked=at(9)), closed_at=at(11, 30)),
        True,
    ),
}


@pytest.mark.parametrize("name", list(R11))
def test_overflow_state_rules_r11_is_kept(name: str) -> None:
    build, expected = R11[name]
    assert N.is_kept(build(), time_passed()) is expected


# --- R12 count_step -------------------------------------------------------------------------


def _step(before: Any, after: Any, today: Any = None) -> Any:
    step = R.ModelOverflowStep(before=before, after=after, micro_usd_per_minute=5000)
    return N.count_step(today or day(runs=3), step)


R12: dict[str, tuple[str, str, dict[str, Any], int, int, int]] = {
    "reserved": ("asked", "reserved", {}, 4, 0, 0),
    "delivered_again": ("reserved", "reserved", {}, 3, 0, 0),
    "start_refused_today": ("reserved", "gave_up", {}, 2, 0, 0),
    "start_refused_of_yesterday": (
        "reserved",
        "gave_up",
        {"reserved_at": at(23, 59, day=26)},
        3,
        0,
        0,
    ),
    "start_unknown": ("reserved", "started", {}, 3, 0, 0),
}


@pytest.mark.parametrize("name", list(R12))
def test_overflow_state_rules_r12_count_step(name: str) -> None:
    before_phase, after_phase, changed, runs, cost, closed = R12[name]
    question = ask()
    reason = "start_refused" if after_phase == "gave_up" else None
    before = record(before_phase, question, **changed)
    after = record(after_phase, question, reason=reason, **changed)
    assert _step(before, after) == day(runs=runs, cost=cost, closed=closed)


def test_overflow_state_rules_r12_an_ended_run_is_counted_in_the_total() -> None:
    question = ask()
    result = _step(record("running", question), record("ended", question))
    assert result == day(runs=3, cost=20000)


def test_overflow_state_rules_r12_a_closed_questions_run_is_counted_apart() -> None:
    before = record("gave_up", reason="caller_gone")
    after = before.model_copy(update={"own_run": seen(before.ask, "success")})
    assert _step(before, after) == day(runs=3, closed=20000)
    assert _step(after, after) == day(runs=3)


# --- R13 reduce -----------------------------------------------------------------------------


def test_overflow_state_rules_r13_a_decision_for_an_unknown_question() -> None:
    question = ask()
    result = N.reduce(state(), decided(question))
    assert result.reduced.ask_id == question.ask_id
    assert result.reduced.record is None
    assert result.reduced.changed is False
    assert result.state.records == ()


def test_overflow_state_rules_r13_the_same_decision_twice() -> None:
    question = ask()
    event = decided(question)
    first = N.reduce(state(record("asked", question), today=day(runs=3)), event)
    assert first.reduced.changed is True
    now_is(first.reduced.record, "reserved")
    assert first.reduced.today.runs == 4
    second = N.reduce(first.state, event)
    assert second.reduced.changed is False
    now_is(second.reduced.record, "reserved")
    assert second.reduced.today.runs == 4


def test_overflow_state_rules_r13_one_place_for_three_decisions() -> None:
    questions = [ask(f"q{n}", pull_request=n) for n in range(1, 4)]
    current = state(*(record("asked", q) for q in questions), today=day(runs=4))
    for question in questions:
        current = N.reduce(current, decided(question)).state
    phases = [only(current.records, q) for q in questions]
    now_is(phases[0], "reserved")
    now_is(phases[1], "stayed", "day_limit")
    now_is(phases[2], "stayed", "day_limit")
    assert current.today.runs == 5


def test_overflow_state_rules_r13_a_repeat_is_in_the_event_and_no_change() -> None:
    question = ask()
    result = N.reduce(state(record("running", question)), asked(question))
    now_is(result.reduced.record, "running")
    assert result.reduced.changed is False


def test_overflow_state_rules_r13_a_failed_backlog_is_a_change() -> None:
    question = ask()
    before = state(record("asked", question, backlog=None))
    reading = backlog(read="failed")
    result = N.reduce(before, backlog_read(question, reading))
    assert result.reduced.changed is True
    assert result.reduced.record.backlog == reading


def test_overflow_state_rules_r13_the_backlog_is_set_once() -> None:
    question = ask()
    before = state(record("asked", question, backlog=backlog(read="failed")))
    result = N.reduce(before, backlog_read(question, backlog(held=50)))
    assert result.reduced.changed is False
    assert result.reduced.record.backlog == backlog(read="failed")


def test_overflow_state_rules_r13_time_with_no_records() -> None:
    result = N.reduce(state(), time_passed())
    assert (result.reduced.changed, result.reduced.due) == (False, ())


def test_overflow_state_rules_r13_a_given_up_run_is_still_due() -> None:
    item = record("gave_up", reason="finish_too_late", reserved_at=at(11, 40))
    item = item.model_copy(update={"own_run": seen(item.ask, "in_progress")})
    result = N.reduce(state(item), time_passed())
    assert result.reduced.changed is False
    assert result.reduced.due == (item,)


def test_overflow_state_rules_r13_known_id_with_other_content() -> None:
    question = ask()
    other = question.model_copy(update={"pull_request": 8})
    result = N.reduce(state(record("asked", question)), asked(other))
    assert result.reduced.changed is False
    assert result.reduced.ask_id == question.ask_id
    assert result.reduced.record is None


def test_overflow_state_rules_r13_asked_reports_what_it_gave_up() -> None:
    old, new = ask(run=100), ask("q2", run=101)
    result = N.reduce(state(record("running", old)), asked(new))
    assert [item.ask.ask_id for item in result.reduced.due] == [old.ask_id]
    assert result.reduced.changed is True


def test_overflow_state_rules_r13_time_prunes_and_raises_the_floor() -> None:
    question = ask(asked=at(10))
    item = record("stayed", question, closed_at=at(10, 0, 1))
    result = N.reduce(state(item), time_passed())
    assert result.state.records == ()
    assert result.state.asked_floor == question.asked_at


def test_overflow_state_rules_r13_no_row_yet() -> None:
    result = N.reduce(None, asked(ask()))
    assert result.state.today == day()
    now_is(result.reduced.record, "asked")
    assert result.state.asked_floor is None


# --- the joined delta -----------------------------------------------------------------------


def test_overflow_state_rules_joined_life_of_one_question() -> None:
    question = ask()
    current = None
    for event in (
        host_reported("A", when=at(11, 30)),
        host_reported("B", when=at(11, 30, 1)),
    ):
        current = N.reduce(current, event).state
    for moment in range(1, 40):
        for name in ("A", "B"):
            when = at(11, 30) + timedelta(seconds=moment * 45 + (name == "B"))
            current = N.reduce(current, host_reported(name, when=when)).state
    for name in ("A", "B"):
        current = N.reduce(current, host_reported(name)).state
    since = current.load.overtaxed_since
    assert since == at(11, 30, 1)
    what = decision(question, since=since)
    phases = []
    for event in (
        asked(question),
        backlog_read(question),
        decided(question, what=what),
        start_answered(question, "accepted"),
        runs_seen(seen(question, "in_progress")),
        runs_seen(seen(question, "success")),
    ):
        step = N.reduce(current, event)
        current = step.state
        phases.append(step.reduced.record or only(current.records, question))
    assert [item.phase.value for item in phases] == [
        "asked",
        "asked",
        "reserved",
        "started",
        "running",
        "ended",
    ]
    name = N.report_name(only(current.records, question), 1)
    current = N.reduce(current, report_read(question, (name,))).state
    now_is(only(current.records, question), "accepted")
    assert current.today == day(runs=1, cost=20000)


def test_overflow_state_rules_handler_and_protocol() -> None:
    handler = N.HandlerCiOverflowReducer()
    request = R.ModelOverflowReduceRequest(state=None, event=asked(ask()))
    assert handler.handle(request) == N.reduce(None, request.event)


def test_overflow_state_rules_an_event_is_told_apart_by_its_kind() -> None:
    event = asked(ask())
    request = R.ModelOverflowReduceRequest.model_validate(
        {"state": None, "event": event.model_dump(mode="json")}
    )
    assert request.event == event


def test_overflow_state_rules_the_arguments_are_not_changed() -> None:
    question = ask()
    before = state(record("asked", question))
    copy = before.model_copy(deep=True)
    N.reduce(before, decided(question))
    assert before == copy


def test_overflow_state_rules_no_field_of_the_events_has_a_default() -> None:
    for name in ("ModelDecided", "ModelTimePassed", "ModelAsked", "ModelOverflowTerms"):
        fields = getattr(R, name).model_fields
        assert all(field.is_required() for field in fields.values()), name
