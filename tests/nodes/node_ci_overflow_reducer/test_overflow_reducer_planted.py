# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two planted wrong versions of each function; a named case refuses each by assertion."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from importlib import import_module
from typing import Any

import pytest

from tests.nodes.node_ci_overflow_reducer import test_overflow_reducer_borders as mine
from tests.nodes.node_ci_overflow_reducer import test_overflow_state_rules as frozen
from tests.nodes.node_ci_overflow_reducer.support import NODE_MODULE, R, backlog, day

pytestmark = pytest.mark.unit

Real = Callable[..., Any]
Wrong = Callable[[Real], Real]


def _copy(item: Any, **update: Any) -> Any:
    return item.model_copy(update=update)


def _keeps_every_old_entry(real: Real) -> Real:
    return lambda load, event: real(load, event) + load.hosts


def _keeps_an_entry_far_ahead(real: Real) -> Real:
    def wrong(load: Any, event: Any) -> Any:
        limit = event.at + timedelta(seconds=event.terms.max_age_seconds)
        ahead = tuple(entry for entry in load.hosts if entry.seen_at > limit)
        return tuple(sorted(real(load, event) + ahead, key=lambda entry: entry.host))

    return wrong


def _takes_an_earlier_event(real: Real) -> Real:
    return lambda load, event: real(_copy(load, judged_at=None), event)


def _keeps_old_terms(real: Real) -> Real:
    return lambda load, event: real(_copy(load, terms=event.terms), event)


def _day_goes_back(real: Real) -> Real:
    def wrong(today: Any, at: Any) -> Any:
        if at.date() < today.day:
            return day(on=at.date())
        return real(today, at)

    return wrong


def _day_of_the_local_date(real: Real) -> Real:
    return lambda today, at: (
        day(on=at.date()) if at.date() != today.day else real(today, at)
    )


def _forgets_the_floor(real: Real) -> Real:
    return lambda state, event: real(_copy(state, asked_floor=None), event)


def _never_supersedes(real: Real) -> Real:
    def wrong(state: Any, event: Any) -> Any:
        old = {item.ask.ask_id: item for item in state.records}
        return tuple(old.get(item.ask.ask_id, item) for item in real(state, event))

    return wrong


def _ignores_the_places(real: Real) -> Real:
    return lambda record, offer: real(record, _copy(offer, places_left=99))


def _decides_without_backlog(real: Real) -> Real:
    return lambda record, offer: real(_copy(record, backlog=backlog()), offer)


def _takes_a_refusal_as_unknown(real: Real) -> Real:
    return lambda record, event: real(
        record, _copy(event, start=R.EnumOverflowStart.UNKNOWN)
    )


def _starts_from_any_phase(real: Real) -> Real:
    return lambda record, event: real(
        _copy(record, phase=R.EnumOverflowPhase.RESERVED), event
    )


def _counts_any_attempt(real: Real) -> Real:
    return lambda record, sighting: real(
        record, _copy(sighting, run=_copy(sighting.run, attempt=1))
    )


def _moves_the_running_time(real: Real) -> Real:
    return lambda record, sighting: _copy(
        real(record, sighting), running_at=sighting.at
    )


def _name_without_attempt(real: Real) -> Real:
    return lambda record, _attempt: real(record, 1)


def _name_with_the_head_commit(real: Real) -> Real:
    return lambda record, attempt: real(record, attempt).replace(
        record.ask.tested_commit, record.ask.head_commit
    )


def _takes_a_cut_list_as_complete(real: Real) -> Real:
    return lambda record, event: real(record, _copy(event, is_complete=True))


def _takes_any_run(real: Real) -> Real:
    return lambda record, event: real(
        record, _copy(event, run_id=record.own_run.run_id)
    )


def _closes_at_the_limit(real: Real) -> Real:
    return lambda record, event: real(
        record, _copy(event, at=event.at + timedelta(seconds=1))
    )


def _closes_a_closed_record(real: Real) -> Real:
    return lambda record, event: real(
        _copy(record, phase=R.EnumOverflowPhase.STARTED), event
    )


def _due_after_a_refusal(real: Real) -> Real:
    return lambda record, event: real(
        _copy(record, reason=R.EnumOverflowReason.CALLER_GONE), event
    )


def _due_for_ever(real: Real) -> Real:
    return lambda record, event: real(
        record, _copy(event, outside_lifetime_minutes=10**6)
    )


def _keeps_for_ever(real: Real) -> Real:
    return lambda record, event: real(record, _copy(event, keep_minutes=10**6))


def _drops_a_due_record(real: Real) -> Real:
    return lambda record, event: (
        real(_copy(record, reserved_at=None), event)
        if record.phase is R.EnumOverflowPhase.GAVE_UP
        else real(record, event)
    )


def _gives_back_a_place_of_any_day(real: Real) -> Real:
    def wrong(today: Any, step: Any) -> Any:
        if step.before is not None:
            step = _copy(step, before=_copy(step.before, reserved_on=today.day))
        return real(today, step)

    return wrong


def _counts_a_closed_run_in_the_total(real: Real) -> Real:
    def wrong(today: Any, step: Any) -> Any:
        if step.before is not None:
            step = _copy(
                step, before=_copy(step.before, phase=R.EnumOverflowPhase.RUNNING)
            )
        return real(today, step)

    return wrong


def _never_rolls_the_day(real: Real) -> Real:
    def wrong(state: Any, event: Any) -> Any:
        answer = real(state, event)
        return _copy(answer, reduced=_copy(answer.reduced, today=state.today))

    return wrong


def _calls_everything_a_change(real: Real) -> Real:
    def wrong(state: Any, event: Any) -> Any:
        answer = real(state, event)
        return _copy(answer, reduced=_copy(answer.reduced, changed=True))

    return wrong


PLANTED: list[tuple[str, Wrong, Callable[[], None]]] = [
    (
        "fold_host",
        _keeps_every_old_entry,
        mine.test_overflow_borders_host_keeps_only_the_newest_entry_of_a_host,
    ),
    (
        "fold_host",
        _keeps_an_entry_far_ahead,
        lambda: mine.test_overflow_borders_host_drops_an_entry_far_ahead(61, False),
    ),
    (
        "fold_load",
        _takes_an_earlier_event,
        frozen.test_overflow_state_rules_r2_an_earlier_event_changes_nothing,
    ),
    (
        "fold_load",
        _keeps_old_terms,
        frozen.test_overflow_state_rules_r2_other_terms_empty_the_load_first,
    ),
    (
        "roll_day",
        _day_goes_back,
        lambda: frozen.test_overflow_state_rules_r3_roll_day(
            "earlier_day_never_goes_back"
        ),
    ),
    (
        "roll_day",
        _day_of_the_local_date,
        lambda: mine.test_overflow_borders_day_is_not_rolled(
            mine.datetime(2026, 12, 28, 0, 30, tzinfo=mine.timezone(timedelta(hours=1)))
        ),
    ),
    (
        "fold_asked",
        _forgets_the_floor,
        frozen.test_overflow_state_rules_r4_a_question_at_the_floor_is_never_taken,
    ),
    (
        "fold_asked",
        _never_supersedes,
        frozen.test_overflow_state_rules_r4_a_newer_workflow_run_supersedes,
    ),
    (
        "fold_decided",
        _ignores_the_places,
        frozen.test_overflow_state_rules_r5_no_place_left,
    ),
    (
        "fold_decided",
        _decides_without_backlog,
        frozen.test_overflow_state_rules_r5_a_record_without_backlog_waits,
    ),
    (
        "fold_start",
        _takes_a_refusal_as_unknown,
        lambda: frozen.test_overflow_state_rules_r6_fold_start("refused"),
    ),
    (
        "fold_start",
        _starts_from_any_phase,
        lambda: mine.test_overflow_borders_start_leaves_other_phases("asked"),
    ),
    (
        "fold_seen",
        _counts_any_attempt,
        frozen.test_overflow_state_rules_r7_a_second_attempt_does_not_count,
    ),
    (
        "fold_seen",
        _moves_the_running_time,
        mine.test_overflow_borders_seen_sets_the_running_time_once,
    ),
    (
        "report_name",
        _name_without_attempt,
        frozen.test_overflow_state_rules_r8_the_name_carries_commit_question_and_attempt,
    ),
    (
        "report_name",
        _name_with_the_head_commit,
        mine.test_overflow_borders_report_name_differs_by_question_and_commit,
    ),
    (
        "fold_report",
        _takes_a_cut_list_as_complete,
        frozen.test_overflow_state_rules_r8_a_cut_list_is_asked_again,
    ),
    (
        "fold_report",
        _takes_any_run,
        frozen.test_overflow_state_rules_r8_only_its_own_run,
    ),
    (
        "fold_time",
        _closes_at_the_limit,
        lambda: mine.test_overflow_borders_time_exactly_at_a_limit_is_in_time(
            lambda: mine.record(question=mine.ask(asked=mine.at(11, 58, 0)))
        ),
    ),
    (
        "fold_time",
        _closes_a_closed_record,
        lambda: mine.test_overflow_borders_time_leaves_closed_records("stayed"),
    ),
    (
        "is_due",
        _due_after_a_refusal,
        lambda: frozen.test_overflow_state_rules_r10_is_due("gave_up_start_refused"),
    ),
    (
        "is_due",
        _due_for_ever,
        lambda: frozen.test_overflow_state_rules_r10_is_due(
            "gave_up_past_the_lifetime"
        ),
    ),
    (
        "is_kept",
        _keeps_for_ever,
        lambda: frozen.test_overflow_state_rules_r11_is_kept(
            "closed_past_the_keep_time"
        ),
    ),
    (
        "is_kept",
        _drops_a_due_record,
        lambda: frozen.test_overflow_state_rules_r11_is_kept("due_and_closed_long_ago"),
    ),
    (
        "count_step",
        _gives_back_a_place_of_any_day,
        lambda: frozen.test_overflow_state_rules_r12_count_step(
            "start_refused_of_yesterday"
        ),
    ),
    (
        "count_step",
        _counts_a_closed_run_in_the_total,
        frozen.test_overflow_state_rules_r12_a_closed_questions_run_is_counted_apart,
    ),
    (
        "reduce",
        _never_rolls_the_day,
        mine.test_overflow_borders_reduce_answers_with_the_rolled_day,
    ),
    (
        "reduce",
        _calls_everything_a_change,
        mine.test_overflow_borders_reduce_a_host_report_is_no_change,
    ),
]


def test_overflow_reducer_planted_covers_every_function_twice() -> None:
    names = [name for name, _, _ in PLANTED]
    assert len(set(names)) == 14
    assert all(names.count(name) == 2 for name in names)


@pytest.mark.parametrize(
    ("name", "wrong", "case"),
    PLANTED,
    ids=[f"{name}-{wrong.__name__.lstrip('_')}" for name, wrong, _ in PLANTED],
)
def test_overflow_reducer_planted_version_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    wrong: Wrong,
    case: Callable[[], None],
) -> None:
    module = import_module(NODE_MODULE)
    case()
    with monkeypatch.context() as patch:
        patch.setattr(module, name, wrong(getattr(module, name)))
        with pytest.raises(AssertionError):
            case()
