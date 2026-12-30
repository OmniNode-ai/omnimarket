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
from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationCheckDue,
    ModelGenerationEarlierRunFound,
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationRow,
    ModelGenerationRunAdmitted,
    ModelGenerationState,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    call_id,
    job_key_of,
)
from omnimarket.models.function_generation.model_messages import ModelPendingCall
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
    ModelFunctionGenerationRunLimits,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    HandlerFunctionGenerationReducer,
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
# A silent test is asked again under its own words and uses up no unanswered call.
LAPSED = (RAN_OUT, "asked again, no answer from a test runner")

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
            if isinstance(m, ModelGenerationVerdict) and m.unserved in LAPSED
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

    # The second unanswered model call of one task closes the run; a silent test never does.
    ends_now = which == "replacement" and kind == "model"
    # A late reply is one step: every call past its time lapses with it, unless one ends the run.
    assert len(loop.ran_out()) == before + (1 if ends_now else len(calls))
    if ends_now:
        (end,) = [m for m in loop.sent if isinstance(m, ModelGenerationEnded)]
        assert end.outcome is EnumRunOutcome.UNSERVED
        assert RAN_OUT in end.error
        return
    replacements = loop.calls(kind)[pending_calls:]
    assert len(replacements) == len(calls)
    assert all(loop.pending(c) for c in replacements)
    again = replacements[-1]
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
    loop.tick_at(sent + timedelta(seconds=500))
    assert len(loop.ran_out()) == len(calls)
    again = loop.calls(kind)[len(calls) :]
    assert all(loop.pending(c) for c in again)
    loop.tick_at(sent + timedelta(seconds=500))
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
            update={
                "sent_at": None,
                "asked_at": None,
                "first_asked_at": None,
                "waiting_since": seen,
            }
        )
        for k, c in row.run.pending.items()
    }
    loop.bus.rows[job_key_of(RUN_ID)] = row.model_copy(
        update={"run": row.run.model_copy(update={"pending": stamped})}
    ).model_dump_json()

    loop.reply(calls[0], seen + timedelta(seconds=LIMIT + 1))

    assert len(loop.ran_out()) == len(calls)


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

    ends_now = kind == "model" and how == "tick"
    assert len(loop.ran_out()) == before + (1 if ends_now else len(calls))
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


# A test command has two clocks. Use the real state_io boundary even between
# messages with identical timestamps. Receipts are delivered only when specified.
_REASK = "asked again, no answer from a test runner"


def _at(seconds: int) -> datetime:
    return AT + timedelta(seconds=seconds)


def _commands(out: list[Any]) -> list[Any]:
    return [
        m for m in out if isinstance(m, ModelTestRunRequest | ModelDelegationRequest)
    ]


def _ended(out: list[Any]) -> ModelGenerationEnded:
    assert not _commands(out), "a terminal step sent another command"
    ends = [m for m in out if isinstance(m, ModelGenerationEnded)]
    assert len(ends) == 1, "expected one terminal event"
    assert ends[0].outcome is EnumRunOutcome.UNSERVED
    return ends[0]


class _Waiting(Loop):
    """The imports gate gives a single real test. The regular frame gives siblings."""

    def __init__(
        self,
        *,
        whole: int,
        own: int = LIMIT,
        imports: bool = True,
        admitted: int | None = 0,
    ) -> None:
        super().__init__()
        self.bus.queue_seconds = 0
        self.bus.hold_receipts = True
        data = contract_data()
        if imports:
            data["imports"] = ["import math"]
        values = {
            "max_tries_without_progress": 3,
            "max_unserved_calls": 2,
            "max_call_wait_seconds": own,
        }
        # Replay on the old schema too, so the control reaches the faulty transition.
        if "max_test_wait_seconds" in ModelFunctionGenerationOverlay.model_fields:
            values["max_test_wait_seconds"] = whole
        self.admission = ModelGenerationRunAdmitted(
            request=request_for(data),
            limits=ModelFunctionGenerationOverlay.model_validate(values),
            admitted_at=None if admitted is None else _at(admitted),
        )
        self.take(self.bus.deliver(self.admission))
        assert self.calls("test"), "admission must actually issue tests"

    @property
    def state(self) -> ModelGenerationState:
        run = self.stored().run
        assert run is not None
        return run

    def due(self, seconds: int) -> list[Any]:
        self.bus.now = _at(seconds)
        return self.take(
            self.bus.deliver(ModelGenerationCheckDue(run_id=RUN_ID, now=self.bus.now))
        )

    def receipt(self, call: Any, seconds: int) -> list[Any]:
        return self.take(
            self.bus.deliver(
                ModelGenerationCallSent(
                    run_id=RUN_ID, call_id=call.correlation_id, sent_at=_at(seconds)
                )
            )
        )

    def result(
        self, reply: ModelTestRunCompleted | ModelGenerationAnswered, seconds: int
    ) -> list[Any]:
        self.bus.now = _at(seconds)
        return self.take(self.bus.deliver(reply))

    def models(self) -> dict[str, ModelDelegationRequest]:
        for test in self.calls("test"):
            self.result(run_tests(test), 0)
        tasks = {self.functions[m.correlation_id]: m for m in self.calls("model")}
        assert {"line_total", "discounted"} <= tasks.keys()
        return tasks

    def check_end(self, out: list[Any], whole: int) -> None:
        end = _ended(out)
        assert (
            end.error.split(";", 1)[0]
            == f"no answer from a test runner within {whole} seconds"
        )
        assert self.state.outcome is EnumRunOutcome.UNSERVED
        assert self.state.pending == {}, "the stored run must cancel every call"

    def check_retry(
        self, original: ModelTestRunRequest, out: list[Any], when: int, first: int
    ) -> ModelTestRunRequest:
        assert len(_commands(out)) == 1, "one silent command must be reissued"
        again = _commands(out)[0]
        assert isinstance(again, ModelTestRunRequest)
        assert again.correlation_id != original.correlation_id
        assert again.model_dump(exclude={"correlation_id"}) == original.model_dump(
            exclude={"correlation_id"}
        )
        assert not self.pending(original)
        pending = self.state.pending[str(again.correlation_id)]
        assert pending.unserved_calls == 0, "a silent test consumed a round"
        assert pending.asked_at == _at(when)
        assert pending.model_dump().get("first_asked_at") == _at(first), (
            "the whole wait moved"
        )
        assert pending.sent_at is pending.waiting_since is None
        assert [m.unserved for m in out if isinstance(m, ModelGenerationVerdict)] == [
            _REASK
        ]
        assert self.state.outcome is None
        return again


@pytest.mark.parametrize("whole", [31, 60, 90, 181])
def test_absent_runner_uses_no_round_until_the_whole_wait(whole: int) -> None:
    loop = _Waiting(whole=whole)
    (test,) = loop.calls("test")
    for second in range(LIMIT, whole, LIMIT):
        assert loop.due(second - 1) == []
        test = loop.check_retry(test, loop.due(second), second, 0)
        loop.bus.restart()
    assert loop.due(whole - 1) == []
    assert loop.pending(test)
    loop.check_end(loop.due(whole), whole)
    closed = loop.stored()
    loop.bus.restart()
    assert loop.due(whole + 1) == [], "closed run ended twice"
    assert loop.reply(test, _at(whole - 1)) == []
    assert loop.stored() == closed


@pytest.mark.parametrize("arrival", [59, 60, 61, 90, 91])
def test_absent_runner_uses_no_round_on_a_reply_before_any_tick(arrival: int) -> None:
    loop = _Waiting(whole=90)
    (test,) = loop.calls("test")
    out = loop.reply(test, _at(arrival))
    if arrival < LIMIT:
        assert any(isinstance(m, ModelGenerationVerdict) and m.passed for m in out)
        assert not loop.pending(test)
    elif arrival < 90:
        loop.check_retry(test, out, arrival, 0)
    else:
        loop.check_end(out, 90)


@pytest.mark.parametrize("arrival", [30, 31, 32])
def test_absent_runner_uses_no_round_whole_wait_precedes_a_good_reply(
    arrival: int,
) -> None:
    loop = _Waiting(whole=31)
    (test,) = loop.calls("test")
    out = loop.reply(test, _at(arrival))
    if arrival == 30:
        assert _commands(out)
        assert not loop.pending(test)
    else:
        loop.check_end(out, 31)


@pytest.mark.parametrize(("whole", "step"), [(90, 60), (31, 31)])
@pytest.mark.parametrize("tick_first", [False, True])
def test_absent_runner_uses_no_round_in_processing_order(
    whole: int, step: int, tick_first: bool
) -> None:
    loop = _Waiting(whole=whole)
    (test,) = loop.calls("test")
    if tick_first:
        out = loop.due(step)
        if step == whole:
            loop.check_end(out, whole)
        else:
            loop.check_retry(test, out, step, 0)
        before = loop.stored()
        assert loop.reply(test, _at(step - 1)) == [], "a retired reply changed the run"
        assert loop.stored() == before
    else:
        assert _commands(loop.reply(test, _at(step - 1)))
        assert not loop.pending(test)
        assert loop.due(step) == []
        assert loop.state.outcome is None


@pytest.mark.parametrize("receipt_first", [False, True])
@pytest.mark.parametrize("other", ["tick", "reply"])
def test_absent_runner_uses_no_round_receipt_and_expiry_order(
    receipt_first: bool, other: str
) -> None:
    loop = _Waiting(whole=90)
    (test,) = loop.calls("test")
    if receipt_first:
        assert loop.receipt(test, 10) == []
    out = loop.due(65) if other == "tick" else loop.reply(test, _at(65))
    if not receipt_first:
        before = loop.stored()
        assert loop.receipt(test, 10) == []
        assert loop.stored() == before
        loop.check_retry(test, out, 65, 0)
    elif other == "tick":
        assert out == []
        assert loop.pending(test)
    else:
        assert any(isinstance(m, ModelGenerationVerdict) and m.passed for m in out)


def test_absent_runner_uses_no_round_receipts_only_move_the_own_wait() -> None:
    loop = _Waiting(whole=90, admitted=5)
    (test,) = loop.calls("test")
    assert loop.state.pending[str(test.correlation_id)].model_dump().get(
        "first_asked_at"
    ) == _at(5), "imports must start at admission"
    assert loop.due(12) == []
    assert loop.receipt(test, 15) == []
    assert loop.receipt(test, 25) == []
    assert loop.due(74) == []
    loop.check_retry(test, loop.due(75), 75, 5)
    assert loop.due(94) == []
    loop.check_end(loop.due(95), 90)


@pytest.mark.parametrize("first", ["tick", "receipt", "reply"])
def test_absent_runner_uses_no_round_unstamped_first_message(first: str) -> None:
    loop = _Waiting(whole=31, admitted=None)
    (test,) = loop.calls("test")
    if first == "reply":
        out = loop.reply(test, _at(200))
        assert any(isinstance(m, ModelGenerationVerdict) and m.passed for m in out), (
            "first stamped reply must be accepted"
        )
        assert not loop.pending(test)
        return
    if first == "receipt":
        assert loop.receipt(test, 7) == []
    else:
        assert loop.due(7) == []
        assert loop.receipt(test, 13) == []
    loop.bus.restart()
    assert loop.due(37) == []
    loop.check_end(loop.due(38), 31)


@pytest.mark.parametrize("sibling_message", ["receipt", "reply"])
def test_absent_runner_uses_no_round_sibling_supplies_the_first_time(
    sibling_message: str,
) -> None:
    loop = _Waiting(whole=31, imports=False, admitted=None)
    sibling, *others = loop.calls("test")
    if sibling_message == "receipt":
        assert loop.receipt(sibling, 17) == []
    else:
        loop.reply(sibling, _at(17))
        assert not loop.pending(sibling)
    loop.bus.restart()
    for other in others:
        pending = loop.state.pending[str(other.correlation_id)]
        assert pending.sent_at is None
        assert pending.model_dump().get("first_asked_at") == _at(17), (
            "sibling did not anchor the whole wait"
        )
    assert loop.due(47) == []
    loop.check_end(loop.due(48), 31)


@pytest.mark.parametrize("kind", ["unrun", "incomplete", "duplicate"])
def test_absent_runner_uses_no_round_only_for_silence(kind: str) -> None:
    loop = _Waiting(whole=90)
    (test,) = loop.calls("test")
    result = run_tests(test)
    assert len(result.results) > 1
    if kind == "unrun":
        reply = result.model_copy(
            update={"unrun": "runner could not start", "results": ()}
        )
    elif kind == "incomplete":
        reply = result.model_copy(update={"results": result.results[:-1]})
    else:
        reply = result.model_copy(
            update={"results": (*result.results, result.results[0])}
        )
    (again,) = _commands(loop.result(reply, 25))
    pending = loop.state.pending[str(again.correlation_id)]
    assert pending.unserved_calls == 1, "a real non-verdict must cost one round"
    assert pending.model_dump().get("first_asked_at") == AT, (
        "unrun reset the test origin"
    )
    assert again.check_ids == test.check_ids
    assert loop.due(84) == []
    loop.check_end(loop.due(90), 90)


def test_absent_runner_uses_no_round_but_model_silence_still_counts() -> None:
    loop = _Waiting(whole=31, imports=False)
    loop.models()
    out = loop.due(60)
    assert _commands(out)
    assert all(isinstance(m, ModelDelegationRequest) for m in _commands(out))
    assert {c.unserved_calls for c in loop.state.pending.values()} == {1}, (
        "model silence must count"
    )
    end = _ended(loop.due(120))
    assert end.error.startswith("no answer within 60 seconds")
    assert loop.state.pending == {}


def test_absent_runner_uses_no_round_new_answer_gets_a_new_whole_wait() -> None:
    loop = _Waiting(whole=31, imports=False)
    original = loop.models()["line_total"]
    bad = answer(original.correlation_id, "return 0")
    (test,) = _commands(
        loop.result(ModelGenerationAnswered.model_validate(bad.model_dump()), 2)
    )
    (repair,) = _commands(loop.reply(test, _at(5)))
    assert isinstance(repair, ModelDelegationRequest), (
        "a real failure must ask for a repair"
    )
    (fresh,) = _commands(loop.reply(repair, _at(12)))
    pending = loop.state.pending[str(fresh.correlation_id)]
    assert pending.model_dump().get("first_asked_at") == _at(12), (
        "new answer inherited the old test's wait"
    )
    assert loop.due(33) == []
    loop.check_end(loop.due(43), 31)


def _pair(
    kinds: str,
    reverse: bool,
    *,
    spent: str = "",
    whole: int = 90,
) -> tuple[_Waiting, list[str]]:
    """Two real outstanding tasks keyed in the requested order in the persisted row."""
    loop = _Waiting(whole=whole, imports=False)
    if "M" in kinds:
        tasks = loop.models()
        if "T" in kinds:
            loop.reply(tasks["line_total"], AT)
    state = loop.state
    available = list(state.pending.values())
    keys = sorted(state.pending)[:2]
    pair = {}
    for key, kind in zip(keys, kinds, strict=True):
        call = next(c for c in available if (c.test_run is not None) == (kind == "T"))
        available.remove(call)
        field = "test_run" if kind == "T" else "delegation"
        request = getattr(call, field).model_copy(update={"correlation_id": UUID(key)})
        pair[key] = call.model_copy(
            update={field: request, "unserved_calls": int(kind in spent)}
        )
    if reverse:
        pair = dict(reversed(pair.items()))
    changed = state.model_copy(update={"pending": pair})
    loop.bus.rows[job_key_of(RUN_ID)] = (
        loop.stored().model_copy(update={"run": changed}).model_dump_json()
    )
    assert list(loop.state.pending) == list(pair), "fixture order was lost"
    return loop, keys


def _late(loop: _Waiting, call: ModelPendingCall, when: int) -> list[Any]:
    if call.test_run is not None:
        return loop.result(run_tests(call.test_run), when)
    assert call.delegation is not None
    result = answer(call.delegation.correlation_id, RIGHT[call.function])
    reply = ModelGenerationAnswered.model_validate(
        {
            **result.model_dump(),
            "prompt_tokens": 17,
            "completion_tokens": 9,
            "total_tokens": 26,
        }
    )
    return loop.result(reply, when)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("source", ["tick", "first_reply", "second_reply"])
@pytest.mark.parametrize(
    ("kinds", "spent", "when", "winner"),
    [
        ("TM", "TM", 60, 1),  # A silent test cannot exhaust the last model round.
        ("MT", "", 90, 1),  # A retryable model must wait for the terminal test.
        ("TT", "", 90, 0),
        ("MT", "M", 90, 0),
        ("TM", "M", 90, 0),
    ],
)
def test_ending_call_comes_first_across_kinds(
    kinds: str, spent: str, when: int, winner: int, source: str, reverse: bool
) -> None:
    loop, keys = _pair(kinds, reverse, spent=spent)
    before = loop.state
    calls = [before.pending[key] for key in keys]
    tokens = (0, 0)
    if source == "tick":
        out = loop.due(when)
    else:
        replying = calls[0 if source == "first_reply" else 1]
        out = _late(loop, replying, when)
        if replying.delegation is not None:
            tokens = (17, 9)
    end = _ended(out)
    assert end.item == calls[winner].gate.split(":", 1)[1], "wrong terminal key"
    if kinds[winner] == "T":
        loop.check_end(out, 90)
    else:
        assert end.error.startswith("no answer within 60 seconds")
    assert keys[1 - winner] in end.error
    assert keys[winner] not in end.error
    assert loop.state.pending == {}
    assert loop.state.sent == before.sent
    assert (end.tokens_in, end.tokens_out) == tokens, (
        "late model tokens lost at termination"
    )
    assert (loop.state.tokens_in, loop.state.tokens_out) == tokens


@pytest.mark.parametrize("kinds", ["TT", "TM", "MT", "MM"])
@pytest.mark.parametrize("source", ["tick", "first_reply", "second_reply"])
def test_ending_call_comes_first_otherwise_retry_by_key(
    kinds: str, source: str
) -> None:
    assignments = []
    for reverse in (False, True):
        loop, keys = _pair(kinds, reverse)
        before = loop.state
        if source == "tick":
            out = loop.due(63)
        else:
            key = keys[0 if source == "first_reply" else 1]
            out = _late(loop, before.pending[key], 63)
        requests = _commands(out)
        assert len(requests) == 2, "one expiry was lost"
        after = loop.state
        assert not set(keys).intersection(after.pending)
        expected = [before.pending[key].gate for key in keys]
        actual = [after.pending[str(m.correlation_id)].gate for m in requests]
        assert actual == expected, "reissues must follow sorted pending keys"
        ids = [m.correlation_id for m in requests]
        assert ids == [
            call_id(RUN_ID, f"{before.contract_hash}:{before.sent + n}") for n in (1, 2)
        ]
        assignments.append(dict(zip(actual, ids, strict=True)))
        for request, kind in zip(requests, kinds, strict=True):
            pending = after.pending[str(request.correlation_id)]
            assert pending.unserved_calls == int(kind == "M"), "wrong round charge"
            assert pending.asked_at == _at(63)
            if kind == "M":
                assert request.emitted_at == _at(63), (
                    "model request used stale stored time"
                )
    assert assignments[0] == assignments[1], "call ids depend on row insertion order"


SPENT = "the token budget is exhausted"


def _rewrite(loop: _Waiting, **update: object) -> None:
    """Change the stored row between two messages, as a later reading of it would find it."""
    changed = loop.state.model_copy(update=update)
    loop.bus.rows[job_key_of(RUN_ID)] = (
        loop.stored().model_copy(update={"run": changed}).model_dump_json()
    )


def _spend(loop: _Waiting, budget: int = 1) -> None:
    _rewrite(loop, token_budget=budget, tokens_in=budget)


def _whole_spent(others: str) -> tuple[_Waiting, ModelTestRunRequest | None]:
    """A spent budget, a test about to pass its whole wait, and no or one other call."""
    if others == "none":
        loop = _Waiting(whole=31)
    else:
        loop, _ = _pair("TM", False, whole=31)
    _spend(loop)
    loop.bus.restart()
    return loop, next(
        (c.test_run for c in loop.state.pending.values() if c.test_run), None
    )


@pytest.mark.parametrize("later", ["answer", "unrun", "tick"])
@pytest.mark.parametrize("others", ["none", "one", "several_tests"])
def test_ending_call_comes_first_with_a_spent_budget(others: str, later: str) -> None:
    if others == "several_tests":
        loop = _Waiting(whole=31, imports=False)
        assert len(loop.state.pending) > 2
        _spend(loop)
        loop.bus.restart()
        test = loop.calls("test")[0]
    else:
        loop, found = _whole_spent(others)
        assert found is not None
        test = found
    before = loop.state
    out = loop.due(31)
    assert not _commands(out)
    (end,) = [m for m in out if isinstance(m, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.UNFINISHED
    assert "no answer from a test runner within 31 seconds" in end.error
    assert SPENT in end.error
    assert loop.state.pending == {}
    assert loop.state.sent == before.sent, "a new call was numbered at the end"
    closed = loop.stored()
    loop.bus.restart()
    if later == "tick":
        assert loop.due(600) == []
    else:
        result = run_tests(test)
        if later == "unrun":
            result = result.model_copy(update={"unrun": "no runner", "results": ()})
        assert loop.result(result, 32) == []
    assert loop.stored() == closed


def _three_models_and_a_test() -> tuple[_Waiting, list[ModelPendingCall]]:
    loop = _Waiting(whole=90, imports=False)
    tasks = loop.models()
    loop.reply(tasks["line_total"], AT)
    models = [c for c in loop.state.pending.values() if c.delegation is not None]
    assert len(models) >= 2
    assert any(c.test_run is not None for c in loop.state.pending.values())
    return loop, models


@pytest.mark.parametrize("budget", [None, 1000, 10])
def test_ending_call_comes_first_counts_every_cancelled_model_call(
    budget: int | None,
) -> None:
    loop, models = _three_models_and_a_test()
    if budget is not None:
        _rewrite(loop, token_budget=budget)
    out = _late(loop, models[0], 90)
    (end,) = [m for m in out if isinstance(m, ModelGenerationEnded)]
    assert not _commands(out)
    assert end.outcome is (
        EnumRunOutcome.UNFINISHED if budget == 10 else EnumRunOutcome.UNSERVED
    )
    assert "no answer from a test runner within 90 seconds" in end.error
    assert (SPENT in end.error) == (budget == 10)
    unanswered = len(models) - 1
    assert end.calls_without_usage == unanswered, "the late reply was charged"
    assert end.tokens_at_least
    assert (end.tokens_in, end.tokens_out) == (17, 9)
    assert loop.state.calls_without_usage == unanswered
    _continued_keeps(loop.state, unanswered)


def _continued_keeps(earlier: ModelGenerationState, unanswered: int) -> None:
    """The next pass of the closed run still says that its total is a lower bound."""
    next_id = UUID("00000000-0000-4000-9000-000000000001")
    reducer = HandlerFunctionGenerationReducer()
    request = request_for(contract_data()).model_copy(
        update={
            "correlation_id": next_id,
            "contract": earlier.contract,
            "frame_source": earlier.frame_source,
            "continues_run_id": earlier.run_id,
        }
    )
    started = reducer.handle(
        ModelGenerationReduceInput(
            state=None,
            message=request,
            limits=ModelFunctionGenerationOverlay.model_validate(
                earlier.limits.model_dump()
            ),
            arrived_at=AT,
        )
    )
    assert started.state is not None
    ((key, _),) = started.state.pending.items()
    read = reducer.handle(
        ModelGenerationReduceInput(
            state=started.state,
            message=ModelGenerationEarlierRunFound(
                correlation_id=UUID(key),
                run_id=next_id,
                earlier_run_id=earlier.run_id,
                run=earlier,
            ),
            arrived_at=AT,
        )
    )
    assert read.state is not None
    assert read.state.calls_without_usage == unanswered


def test_ending_call_comes_first_counts_models_an_exhausted_call_cancels() -> None:
    loop = _Waiting(whole=900, imports=False)
    loop.models()
    loop.due(60)
    calls = len(loop.state.pending)
    assert calls > 1
    end = _ended(loop.due(120))
    assert end.calls_without_usage == 2 * calls, "a cancelled call was not counted"
    assert end.tokens_at_least


def test_ending_call_comes_first_counts_models_a_refused_row_leaves_open() -> None:
    loop, models = _three_models_and_a_test()
    held = ModelFunctionGenerationRunLimits.model_validate(
        {**loop.state.limits.model_dump(), "max_test_wait_seconds": None}
    )
    _rewrite(loop, limits=held)
    out = loop.due(1)
    (end,) = [m for m in out if isinstance(m, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.calls_without_usage == len(models)
    assert end.tokens_at_least


@pytest.mark.parametrize("last_round", ["", "M"])
@pytest.mark.parametrize("test_beside", [True, False])
def test_absent_runner_uses_no_round_beside_a_retired_model_call(
    test_beside: bool, last_round: str
) -> None:
    loop, _ = _pair("TM", False, whole=300, spent=last_round)
    calls = loop.state.pending
    test = next(c.test_run for c in calls.values() if c.test_run)
    assert test is not None
    model_key = next(k for k, c in calls.items() if c.delegation)
    if not test_beside:
        _rewrite(loop, pending={model_key: calls[model_key]})
    else:
        loop.receipt(test, 10)
    _spend(loop)
    loop.bus.restart()
    sent = loop.state.sent
    out = loop.due(60)
    assert not _commands(out), "a spent budget asked again"
    assert model_key not in loop.state.pending
    assert loop.state.sent == sent
    assert loop.state.calls_without_usage == 1
    if not test_beside:
        (end,) = [m for m in out if isinstance(m, ModelGenerationEnded)]
        assert end.outcome is EnumRunOutcome.UNFINISHED
        assert end.error == SPENT
        assert loop.due(61) == []
        return
    assert loop.state.outcome is None
    loop.bus.restart()
    answered = loop.reply(test, _at(69))
    assert any(isinstance(m, ModelGenerationVerdict) and m.passed for m in answered)


def test_absent_runner_uses_no_round_and_a_receipt_never_moves_the_first_time() -> None:
    loop = _Waiting(whole=90, admitted=20)
    (test,) = loop.calls("test")
    assert loop.receipt(test, 5) == []
    held = loop.state.pending[str(test.correlation_id)]
    assert held.first_asked_at == _at(20), "an earlier stamp moved the whole wait"
    test = loop.check_retry(test, loop.due(65), 65, 20)
    assert loop.due(109) == []
    loop.check_end(loop.due(110), 90)


def test_ending_call_comes_first_every_overdue_sibling_of_a_missed_reply() -> None:
    loop = _Waiting(whole=900, imports=False)
    before = loop.state
    keys = sorted(before.pending)
    assert len(keys) > 2
    replying = before.pending[keys[-1]]
    assert replying.test_run is not None
    requests = _commands(loop.result(run_tests(replying.test_run), 63))
    wanted = [before.pending[k].test_run for k in keys]
    assert [m.item for m in requests] == [t.item for t in wanted if t is not None]
    assert not set(keys).intersection(loop.state.pending)


def test_ending_call_comes_first_retry_never_carries_an_older_time() -> None:
    loop, keys = _pair("TM", False, whole=900)
    _rewrite(loop, emitted_at=_at(100))
    requests = _commands(_late(loop, loop.state.pending[keys[1]], 63))
    (model,) = [m for m in requests if isinstance(m, ModelDelegationRequest)]
    assert model.emitted_at == _at(100), "the request is older than the stored run"
    assert loop.state.emitted_at == _at(100)


@pytest.mark.parametrize(("when", "ends"), [(60, False), (90, True)])
def test_ending_call_comes_first_is_never_a_retired_model_call(
    when: int, ends: bool
) -> None:
    loop, keys = _pair("MT", False, spent="M")
    _spend(loop)
    out = loop.due(when)
    assert keys[0] not in loop.state.pending, "the model call was not retired"
    if ends:
        (end,) = [m for m in out if isinstance(m, ModelGenerationEnded)]
        assert end.outcome is EnumRunOutcome.UNFINISHED
        assert loop.state.pending == {}
    else:
        (again,) = _commands(out)
        assert isinstance(again, ModelTestRunRequest), "the silent test was left out"
