# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every call has a deadline of its own, counted from when it was sent (OMN-28637).

The loop runs over ``LoopBus``. A state event waits ten seconds in the queue before its commands are sent, and
the moment each command leaves the loop is recorded by the bus itself (``sent_record``), never read from the
stored state. A test call's record is the runner's receipt of the command.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Literal

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationEnded,
    ModelGenerationRow,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
    job_key_of,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus, tick
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    RUN_ID,
    answer,
    contract_data,
    request_for,
    run_request,
    run_tests,
)

LIMIT = 60
QUEUE = 10
RAN_OUT = f"no answer within {LIMIT} seconds"

Kind = Literal["model", "test"]


def _tick(at: datetime) -> Any:
    return tick(at, 0)


class Loop:
    """A run on a bus with a queue, and what is waiting for it."""

    def __init__(self) -> None:
        self.bus = LoopBus()
        self.bus.queue_seconds = QUEUE
        self.sent: list[Any] = []
        self.functions: dict[Any, str] = {}

    def take(self, out: list[Any]) -> list[Any]:
        for message in out:
            self.sent.append(message)
            if isinstance(message, ModelGenerationTaskRequested):
                self.functions[message.task_correlation_id] = message.function
        return out

    def calls(self, kind: Kind) -> list[Any]:
        wanted = ModelDelegationRequest if kind == "model" else ModelTestRunRequest
        return [m for m in self.sent if isinstance(m, wanted)]

    def sent_at(self, call: Any) -> datetime:
        return self.bus.sent_record[call.correlation_id]

    def reply(self, call: Any, at: datetime) -> list[Any]:
        """The reply to one call, entering the loop at ``at``."""
        self.bus.now = at
        if isinstance(call, ModelTestRunRequest):
            return self.take(self.bus.deliver(run_tests(call)))
        body = RIGHT[self.functions[call.correlation_id]]
        answered = ModelGenerationAnswered.model_validate(
            answer(call.correlation_id, body).model_dump()
        )
        return self.take(self.bus.deliver(answered))

    def tick_at(self, at: datetime) -> list[Any]:
        return self.take(self.bus.deliver(_tick(at)))

    def ran_out(self) -> list[ModelGenerationVerdict]:
        return [
            m
            for m in self.sent
            if isinstance(m, ModelGenerationVerdict) and m.unserved == RAN_OUT
        ]

    def stored(self) -> ModelGenerationRow:
        return ModelGenerationRow.model_validate_json(self.bus.rows[job_key_of(RUN_ID)])

    def pending(self, call: Any) -> bool:
        run = self.stored().run
        assert run is not None
        return str(call.correlation_id) in run.pending


def _started(kind: Kind) -> tuple[Loop, list[Any]]:
    """A run with first calls of ``kind`` out: the planted bodies' tests, or the model tasks."""
    loop = Loop()
    out = loop.take(loop.bus.deliver(run_request()))
    if kind == "model":
        for test_run in list(out):
            if isinstance(test_run, ModelTestRunRequest):
                out.extend(loop.reply(test_run, loop.sent_at(test_run)))
    return loop, loop.calls(kind)


def _replaced(kind: Kind) -> tuple[Loop, list[Any]]:
    """A run whose first calls of ``kind`` ran out, with their replacements out."""
    loop, first = _started(kind)
    before = len(loop.calls(kind))
    loop.tick_at(max(loop.sent_at(c) for c in first) + timedelta(seconds=LIMIT))
    again = loop.calls(kind)[before:]
    assert len(again) == len(first)
    return loop, again


_CALLS = {"first": _started, "replacement": _replaced}


@pytest.mark.parametrize("which", list(_CALLS))
@pytest.mark.parametrize("kind", ["model", "test"])
@pytest.mark.parametrize("early_tick", [True, False], ids=["early_tick", "late_tick"])
def test_own_deadline_per_call_takes_an_answer_that_the_queue_would_have_cut_off(
    which: str, kind: Kind, early_tick: bool
) -> None:
    """Counted from the queue the deadline has passed; counted from the sending it has not."""
    loop, calls = _CALLS[which](kind)
    call = calls[-1]
    sent = loop.sent_at(call)
    arrives = sent - timedelta(seconds=QUEUE) + timedelta(seconds=LIMIT + 5)
    assert sent + timedelta(seconds=LIMIT) - arrives == timedelta(seconds=5)
    if early_tick:
        loop.tick_at(sent + timedelta(seconds=30))
    before = len(loop.ran_out())

    loop.reply(call, arrives)

    assert len(loop.ran_out()) == before
    assert not loop.pending(call)
    if not early_tick:
        loop.tick_at(sent + timedelta(seconds=500))
        assert not loop.pending(call)


@pytest.mark.parametrize("which", list(_CALLS))
@pytest.mark.parametrize("kind", ["model", "test"])
@pytest.mark.parametrize("early_tick", [True, False], ids=["early_tick", "late_tick"])
def test_own_deadline_per_call_refuses_a_late_answer_with_or_without_a_tick(
    which: str, kind: Kind, early_tick: bool
) -> None:
    loop, calls = _CALLS[which](kind)
    call = calls[-1]
    sent = loop.sent_at(call)
    late = sent + timedelta(seconds=LIMIT + 1)
    if early_tick:
        loop.tick_at(sent + timedelta(seconds=LIMIT - 1))
    before, pending_calls = len(loop.ran_out()), len(loop.calls(kind))

    loop.reply(call, late)

    assert len(loop.ran_out()) == before + 1
    if which == "replacement":
        # The second unanswered call of one task closes the run.
        (end,) = [m for m in loop.sent if isinstance(m, ModelGenerationEnded)]
        assert end.outcome is EnumRunOutcome.UNSERVED
        assert RAN_OUT in end.error
        return
    (again,) = loop.calls(kind)[pending_calls:]
    assert loop.pending(again)
    if early_tick:
        return
    # The delayed tick: nothing more runs out, and the replacement keeps its full own time.
    own = loop.sent_at(again)
    loop.tick_at(own + timedelta(seconds=1))
    assert not loop.pending(call)
    assert loop.pending(again)
    loop.tick_at(own + timedelta(seconds=LIMIT - 1))
    assert loop.pending(again)


@pytest.mark.parametrize("kind", ["model", "test"])
def test_own_deadline_per_call_is_not_moved_by_a_late_or_repeated_tick(
    kind: Kind,
) -> None:
    loop, calls = _started(kind)
    sent = min(loop.sent_at(c) for c in calls)
    for seconds in (50, 50, 59, 59):
        loop.tick_at(sent + timedelta(seconds=seconds))
    assert loop.ran_out() == []
    # A tick late by a long way ends the calls; their replacements count from their own sending.
    loop.tick_at(sent + timedelta(seconds=900))
    assert len(loop.ran_out()) == len(calls)
    again = loop.calls(kind)[len(calls) :]
    assert all(loop.pending(c) for c in again)
    loop.tick_at(sent + timedelta(seconds=900))
    loop.tick_at(min(loop.sent_at(c) for c in again) + timedelta(seconds=LIMIT - 1))
    assert all(loop.pending(c) for c in again)


def test_own_deadline_per_call_ends_exactly_at_the_stored_time_with_no_earlier_tick() -> (
    None
):
    loop, calls = _started("model")
    sent = loop.sent_at(calls[0])
    loop.tick_at(sent + timedelta(seconds=LIMIT))
    assert len(loop.ran_out()) == len(calls)


def test_own_deadline_per_call_keeps_the_first_send_time_of_a_repeated_state_event() -> (
    None
):
    loop, calls = _started("model")
    run = loop.stored().run
    assert run is not None
    key = str(calls[0].correlation_id)
    first = run.pending[key].sent_at
    assert first == loop.sent_at(calls[0])
    loop.bus.now = first + timedelta(seconds=40)
    # The state event delivered again, its receipt with the later time.
    repeated = ModelGenerationStateReduced(
        run_id=RUN_ID, open=True, emissions=(calls[0],)
    )
    for message in loop.bus._orchestrator.handle(repeated):
        if isinstance(message, ModelGenerationCallSent):
            assert message.sent_at != first
            loop.bus.deliver(message)

    again = loop.stored().run
    assert again is not None
    assert again.pending[key].sent_at == first


def test_own_deadline_per_call_writes_no_more_rows_on_quiet_ticks() -> None:
    """60 ticks inside the limit: nothing to write but what a run without send times writes once."""
    loop, calls = _started("model")
    first = min(loop.sent_at(c) for c in calls)
    loop.bus.writes.clear()
    for index in range(60):
        loop.tick_at(first + timedelta(seconds=index))
    assert loop.bus.writes == []
    assert loop.ran_out() == []


def test_own_deadline_per_call_of_a_run_stored_before_it_counts_from_the_first_tick() -> (
    None
):
    """No send time is stored: the first tick that sees the call starts its time, as before."""
    loop, calls = _started("model")
    row = loop.stored()
    assert row.run is not None
    untimed = {
        k: c.model_copy(update={"sent_at": None, "asked_at": None})
        for k, c in row.run.pending.items()
    }
    loop.bus.rows[job_key_of(RUN_ID)] = row.model_copy(
        update={"run": row.run.model_copy(update={"pending": untimed})}
    ).model_dump_json()
    seen = AT + timedelta(seconds=1000)

    loop.tick_at(seen)
    loop.tick_at(seen + timedelta(seconds=LIMIT - 1))
    assert loop.ran_out() == []
    loop.tick_at(seen + timedelta(seconds=LIMIT))

    assert len(loop.ran_out()) == len(calls)


@pytest.mark.parametrize("kind", ["model", "test"])
def test_own_deadline_per_call_answer_to_an_untimed_call_is_judged_from_its_stamp(
    kind: Kind,
) -> None:
    loop, calls = _started(kind)
    row = loop.stored()
    assert row.run is not None
    seen = AT + timedelta(seconds=1000)
    stamped = {
        k: c.model_copy(
            update={"sent_at": None, "asked_at": None, "waiting_since": seen}
        )
        for k, c in row.run.pending.items()
    }
    loop.bus.rows[job_key_of(RUN_ID)] = row.model_copy(
        update={"run": row.run.model_copy(update={"pending": stamped})}
    ).model_dump_json()

    loop.reply(calls[0], seen + timedelta(seconds=LIMIT + 1))

    assert len(loop.ran_out()) == 1


# -- the send receipt is not there: not yet, or never ------------------------


def _unreceipted(kind: Kind, how: str, queue: int = 0) -> tuple[Loop, list[Any]]:
    """Calls of ``kind`` out, sent by one of the three senders, with no receipt at the reducer.

    ``admission``: the run command (the planted bodies' tests, or the import test).
    ``reply``: a test verdict (the first model tasks). ``tick``: a replacement of a call that ran out.
    """
    loop = Loop()
    loop.bus.queue_seconds = queue
    loop.bus.hold_receipts = True
    out = loop.take(loop.bus.deliver(run_request()))
    if how != "admission" and kind == "model":
        for test_run in list(out):
            if isinstance(test_run, ModelTestRunRequest):
                loop.reply(test_run, loop.sent_at(test_run))
    calls = loop.calls(kind)
    if how == "tick":
        before = len(calls)
        loop.tick_at(max(loop.sent_at(c) for c in calls) + timedelta(seconds=LIMIT))
        calls = loop.calls(kind)[before:]
    assert calls
    assert loop.bus.held
    return loop, calls


_UNRECEIPTED = [
    ("test", "admission"),
    ("test", "tick"),
    ("model", "reply"),
    ("model", "tick"),
]


@pytest.mark.parametrize(("kind", "how"), _UNRECEIPTED)
def test_own_deadline_per_call_refuses_a_late_answer_that_beats_its_receipt(
    kind: Kind, how: str
) -> None:
    loop, calls = _unreceipted(kind, how)
    call = calls[-1]
    before, sent_before = len(loop.ran_out()), len(loop.sent)

    loop.reply(call, loop.sent_at(call) + timedelta(seconds=LIMIT + 1))

    assert len(loop.ran_out()) == before + 1
    # Nothing was judged: what left is the lapse, a replacement or the end.
    assert not [
        m
        for m in loop.sent[sent_before:]
        if getattr(m, "passed", None)
        or getattr(m, "outcome", None) is EnumRunOutcome.TESTS_PASSED
    ]


@pytest.mark.parametrize(("kind", "how"), _UNRECEIPTED)
def test_own_deadline_per_call_takes_a_timely_answer_that_beats_its_receipt(
    kind: Kind, how: str
) -> None:
    loop, calls = _unreceipted(kind, how)
    call = calls[-1]
    before = len(loop.ran_out())

    loop.reply(call, loop.sent_at(call) + timedelta(seconds=LIMIT - 1))

    assert len(loop.ran_out()) == before
    assert not loop.pending(call)


@pytest.mark.parametrize(("kind", "how"), _UNRECEIPTED)
def test_own_deadline_per_call_of_a_lost_receipt_ends_at_the_stored_time(
    kind: Kind, how: str
) -> None:
    loop, calls = _unreceipted(kind, how)
    sent = max(loop.sent_at(c) for c in calls)
    loop.tick_at(sent + timedelta(seconds=LIMIT - 1))
    assert all(loop.pending(c) for c in calls)

    loop.tick_at(sent + timedelta(seconds=LIMIT))

    assert not any(loop.pending(c) for c in calls)


def test_own_deadline_per_call_of_the_import_test_needs_no_receipt() -> None:
    data = contract_data()
    data["imports"] = ["import math"]
    loop = Loop()
    loop.bus.queue_seconds = 0
    loop.bus.hold_receipts = True
    loop.take(loop.bus.deliver(request_for(data)))
    (call,) = loop.calls("test")
    loop.tick_at(loop.sent_at(call) + timedelta(seconds=LIMIT))
    assert not loop.pending(call)


def test_own_deadline_per_call_counts_from_the_admission_not_the_run_command() -> None:
    """A run command that waited longer than the limit before it was read keeps its first calls."""
    loop = Loop()
    loop.bus.queue_seconds = 0
    loop.bus.hold_receipts = True
    loop.bus.now = AT + timedelta(seconds=10 * LIMIT)
    loop.take(loop.bus.deliver(run_request()))
    calls = loop.calls("test")
    loop.tick_at(loop.sent_at(calls[0]) + timedelta(seconds=LIMIT - 1))
    assert all(loop.pending(c) for c in calls)


@pytest.mark.parametrize(("kind", "how"), _UNRECEIPTED)
def test_own_deadline_per_call_with_no_receipt_counts_from_the_asking(
    kind: Kind, how: str
) -> None:
    """The queue is not known without a receipt, so it counts: never later than from the sending."""
    loop, calls = _unreceipted(kind, how, queue=QUEUE)
    asked = max(loop.sent_at(c) for c in calls) - timedelta(seconds=QUEUE)

    loop.tick_at(asked + timedelta(seconds=LIMIT))

    assert not any(loop.pending(c) for c in calls)


def test_own_deadline_per_call_takes_a_receipt_that_comes_after_a_tick() -> None:
    """A late receipt still moves the start from the asking to the sending."""
    loop, calls = _unreceipted("model", "reply", queue=QUEUE)
    loop.tick_at(loop.sent_at(calls[0]) + timedelta(seconds=1))
    for receipt in loop.bus.held:
        loop.take(loop.bus.deliver(receipt))

    loop.tick_at(loop.sent_at(calls[0]) + timedelta(seconds=LIMIT - 1))

    assert all(loop.pending(c) for c in calls)


def test_own_deadline_per_call_reads_a_row_written_without_the_time_of_asking() -> None:
    """A row of an earlier release has no such key: it is read, not refused."""
    loop, calls = _started("model")
    row = json.loads(loop.bus.rows[job_key_of(RUN_ID)])
    for call in row["run"]["pending"].values():
        del call["asked_at"]
    loop.bus.rows[job_key_of(RUN_ID)] = json.dumps(row)

    loop.tick_at(loop.sent_at(calls[0]) + timedelta(seconds=1))

    assert loop.stored().run is not None
    assert all(loop.pending(c) for c in calls)
    assert not [m for m in loop.sent if isinstance(m, ModelGenerationEnded)]
