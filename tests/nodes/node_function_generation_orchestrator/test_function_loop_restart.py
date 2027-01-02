# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run survives a restart of the loop's reducer and orchestrator (OMN-28423).

The limits are those of ``loop_bus.limits``; in a runtime they are read from the settings
store. The plant "the state lives in the process" turns
``test_a_stopped_run_continues_with_only_the_functions_that_had_not_passed`` red: after the
restart the answers find no run, so no end event comes.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationEnded,
    ModelGenerationRow,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
    job_key_of,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    StateIoCodec,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus, tick
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    _call,
    _check,
    _function,
    _int,
    answer,
    frame_of,
    run_request,
    run_tests,
)
from tests.nodes.node_function_generation_reducer.next_pass_harness import Loop


def _answered(call: Any, body: str) -> ModelGenerationAnswered:
    return ModelGenerationAnswered.model_validate(answer(call, body).model_dump())


class _Drive:
    """Serve what left the loop, remembering every call ever sent."""

    def __init__(self, bus: LoopBus) -> None:
        self.bus = bus
        self.queue: list[Any] = []
        self.sent: list[Any] = []
        self.functions: dict[Any, str] = {}

    def take(self, out: list[Any]) -> None:
        for message in out:
            self.sent.append(message)
            self.queue.append(message)
            if isinstance(message, ModelGenerationTaskRequested):
                self.functions[message.task_correlation_id] = message.function

    def calls(self) -> list[ModelDelegationRequest]:
        return [m for m in self.sent if isinstance(m, ModelDelegationRequest)]

    def step(self) -> None:
        message = self.queue.pop(0)
        if isinstance(message, ModelTestRunRequest):
            self.take(self.bus.deliver(run_tests(message)))
        elif isinstance(message, ModelDelegationRequest):
            body = RIGHT[self.functions[message.correlation_id]]
            self.take(self.bus.deliver(_answered(message.correlation_id, body)))

    def run(self) -> None:
        while self.queue:
            self.step()

    def passed_functions(self) -> set[str]:
        return {
            m.item
            for m in self.sent
            if isinstance(m, ModelGenerationVerdict)
            and m.level.value == "function"
            and m.kept
        }

    def ends(self) -> list[ModelGenerationEnded]:
        return [m for m in self.sent if isinstance(m, ModelGenerationEnded)]


def test_a_stopped_run_continues_with_only_the_functions_that_had_not_passed() -> None:
    drive = _Drive(LoopBus())
    drive.take(drive.bus.deliver(run_request()))
    while len(drive.passed_functions()) < 2:
        drive.step()
    passed = drive.passed_functions()
    before = len(drive.calls())
    drive.bus.restart()
    drive.run()

    (end,) = drive.ends()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    later = [drive.functions[c.correlation_id] for c in drive.calls()[before:]]
    assert not passed & set(later)
    ids = [c.correlation_id for c in drive.calls()]
    assert len(ids) == len(set(ids))


def test_an_answer_to_a_call_that_was_out_is_taken_after_the_restart() -> None:
    bus = LoopBus()
    drive = _Drive(bus)
    drive.take(bus.deliver(run_request()))
    bus.restart()
    drive.run()

    assert [e.outcome for e in drive.ends()] == [EnumRunOutcome.TESTS_PASSED]
    assert all(
        v.tries == 0 for v in drive.sent if isinstance(v, ModelGenerationVerdict)
    )


def test_a_call_whose_answer_is_lost_is_counted_as_unserved_after_the_restart() -> None:
    bus = LoopBus()
    drive = _Drive(bus)
    drive.take(bus.deliver(run_request()))
    bus.restart()
    # The lost calls are test commands: they end the run once the stored longest test wait is over.
    for index in range(12):
        drive.take(bus.deliver(tick(AT, index)))

    assert [e.outcome for e in drive.ends()] == [EnumRunOutcome.UNSERVED]
    verdicts = [v for v in drive.sent if isinstance(v, ModelGenerationVerdict)]
    assert all(v.unserved and v.tries == 0 for v in verdicts)


def test_two_runs_at_once_keep_apart() -> None:
    bus = LoopBus()
    first = run_request()
    second = first.model_copy(
        update={"correlation_id": first.correlation_id.__class__(int=7 << 100)}
    )
    one, two = _Drive(bus), _Drive(bus)
    one.take(bus.deliver(first))
    two.take(bus.deliver(second))
    bus.restart()
    while one.queue or two.queue:
        for drive in (one, two):
            if drive.queue:
                drive.step()

    for drive, request in ((one, first), (two, second)):
        (end,) = drive.ends()
        assert end.outcome is EnumRunOutcome.TESTS_PASSED
        assert end.run_id == request.correlation_id
    calls = {c.correlation_id for c in one.calls()}
    assert not calls & {c.correlation_id for c in two.calls()}
    assert {job_key_of(c) for c in calls} == {job_key_of(first.correlation_id)}


def test_a_finished_run_is_not_started_again_by_a_redelivered_event() -> None:
    bus = LoopBus()
    drive = _Drive(bus)
    drive.take(bus.deliver(run_request()))
    drive.run()
    bus.restart()

    assert bus.deliver(run_request()) == []
    call = drive.calls()[0]
    body = RIGHT[drive.functions[call.correlation_id]]
    assert bus.deliver(_answered(call.correlation_id, body)) == []
    listed = ModelGenerationRow.model_validate_json(bus.rows[OPEN_RUNS_KEY])
    assert listed.open_runs == ()
    for index in range(3):
        assert bus.deliver(tick(AT, index)) == []


def test_a_redelivered_state_event_names_the_same_calls_and_each_ask_its_own() -> None:
    """The receiver knows a repeat by the call id, so two asks never share one (OMN-28637)."""
    bus = LoopBus()
    events: list[ModelGenerationStateReduced] = []
    real = bus._orchestrator.handle

    def recording(message: Any) -> list[Any]:
        if isinstance(message, ModelGenerationStateReduced):
            events.append(message)
        return list(real(message))

    bus._orchestrator.handle = recording
    drive = _Drive(bus)
    drive.take(bus.deliver(run_request()))
    drive.run()

    commands = ModelDelegationRequest | ModelTestRunRequest
    sent = [m.correlation_id for m in drive.sent if isinstance(m, commands)]
    assert len(sent) == len(set(sent))
    for event in events:
        first = [m.correlation_id for m in real(event) if isinstance(m, commands)]
        again = [m.correlation_id for m in real(event) if isinstance(m, commands)]
        assert first == again


def _additions(names: list[str]) -> dict[str, Any]:
    def check(name, index, label):
        return _check(label, name, [1], {"value": _int(1)}, _int(index + 1))

    def level(label):
        return {
            "requirements": [{"number": 1, "text": "Add one."}],
            "done": [check("add_one", 1, label)],
        }

    functions = [
        _function(
            name,
            {"value": "int"},
            "int",
            [f"Add {i}."],
            [check(name, i, f"case_{name}")],
        )
        for i, name in enumerate(names, start=1)
    ]
    return {
        "task": "Add constants.",
        "parts": [{"name": "add", "functions": functions, "level": level("part")}],
        "workflow": level("workflow"),
        "runtime": level("runtime"),
    }


def test_five_functions_continue_after_budget_drains_open_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["add_one", "add_two", "add_three", "add_four", "add_five"]
    data = _additions(names)
    loop = Loop(monkeypatch)
    first, second = uuid4(), uuid4()
    loop.run(first, data, frame_of(data), token_budget=2)
    assert loop.functions_asked(first) == names
    for i, name in enumerate(names, start=1):
        assert not loop.ends(first), (
            "an open answer was dropped after reaching the budget"
        )
        body = f"return value  + {i}" if i <= 3 else "return 0"
        loop.answer(loop.call(first, name), body)
    assert len(loop.ends(first)) == 1, (
        "expected one end after draining all five answers"
    )
    (partial,) = loop.ends(first)
    assert partial.outcome.value == "unfinished"
    assert loop.functions_asked(first) == names
    assert (partial.tokens_in, partial.tokens_out) == (5, 5)
    before = loop.row(first)["run"]
    assert sorted(before["ready"]) == sorted(names[:3])
    loop.run(second, data, frame_of(data), continues_run_id=first, token_budget=20)
    assert loop.functions_asked(second) == names[3:]
    for i, name in enumerate(names[3:], start=4):
        loop.answer(loop.call(second, name), f"return value + {i}", (2, 1))
    (end,) = loop.ends(second)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert (end.run_id, end.continues_run_id) == (second, first)
    assert (end.tokens_in, end.tokens_out) == (4, 2)
    assert (end.total_tokens_in, end.total_tokens_out) == (9, 7)
    assert set(end.kept_functions) == set(names[:3])
    assert loop.row(first)["run"] == before
    assert StateIoCodec().flush(job_key_of(first)) is None, (
        "a write was staged for the previous pass"
    )
    joined = [
        r.module_source
        for r in loop.tests(second)
        if r.level is EnumGenerationLevel.PART
    ]
    assert joined
    for name in names[:3]:
        body = before["bodies"][name]
        assert loop.row(second)["run"]["bodies"][name] == body
        assert body in joined[0]
        assert body in end.module_source


def test_waiting_for_an_earlier_pass_expires_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    loop.deaf_reader = True
    data = _additions(["add_one"])
    first, second = uuid4(), uuid4()
    loop.run(second, data, frame_of(data), continues_run_id=first)
    assert not loop.tests(second)
    wait = loop.row(second)["run"]["limits"]["max_call_wait_seconds"]
    loop.later(wait - 1)
    assert not loop.ends(second)
    loop.later(wait)
    loop.later(wait + 1)
    assert len(loop.ends(second)) == 1, (
        "a missing earlier row must time out exactly once"
    )
    (end,) = loop.ends(second)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert str(first) in end.error
    assert not loop.calls(second)


def test_spent_pass_counts_unanswered_calls_across_three_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    data = _additions(["add_one", "add_two", "add_three"])
    first, second, third = uuid4(), uuid4(), uuid4()
    loop.run(first, data, frame_of(data), token_budget=2)
    loop.answer(loop.call(first, "add_one"), "return value + 1")
    assert not loop.ends(first)
    loop.later(loop.row(first)["run"]["limits"]["max_call_wait_seconds"])
    assert len(loop.ends(first)) == 1, (
        "a spent pass must close once when outstanding calls expire"
    )
    (unfinished,) = loop.ends(first)
    assert unfinished.outcome is EnumRunOutcome.UNFINISHED
    assert unfinished.calls_without_usage == 2
    assert unfinished.tokens_at_least
    assert unfinished.ready_functions == ("add_one",)
    assert len(loop.calls(first)) == 3
    loop.answer(loop.call(first, "add_two"), "return value + 2")
    assert loop.ends(first) == [unfinished]

    loop.run(second, data, frame_of(data), continues_run_id=first, token_budget=2)
    (spent,) = loop.ends(second)
    assert not loop.calls(second)
    assert spent.outcome is EnumRunOutcome.UNFINISHED
    assert spent.kept_functions == ("add_one",)
    assert spent.calls_without_usage == 2
    assert spent.tokens_at_least
    loop.send(loop.read_answers[-1])
    assert loop.ends(second) == [spent]

    loop.run(third, data, frame_of(data), continues_run_id=second)
    assert loop.functions_asked(third) == ["add_two", "add_three"]
    loop.answer(loop.call(third, "add_two"), "return value + 2")
    loop.answer(loop.call(third, "add_three"), "return value + 3")
    (end,) = loop.ends(third)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert end.token_budget is None
    assert (end.total_tokens_in, end.total_tokens_out) == (3, 3)
    assert end.tokens_at_least
    assert end.calls_without_usage == 2


def test_candidates_are_checked_against_the_new_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    first, second = uuid4(), uuid4()
    names = ["add_one", "add_two", "add_three", "add_four"]
    data = _additions(names)
    helper, changed, caller, renamed = data["parts"][0]["functions"]
    caller["calls"] = ["add_one"]
    caller["done"][0]["calls"] = [_call("add_one", value=_int(1))]
    loop.run(first, data, frame_of(data))
    for name, body in zip(
        names,
        [
            "return value + 1",
            "return value + 2",
            "return add_one(value) + 2",
            "return value + 4",
        ],
        strict=True,
    ):
        loop.answer(loop.call(first, name), body)
    (original,) = loop.ends(first)
    assert original.outcome is EnumRunOutcome.TESTS_PASSED
    changed["done"][0]["expected"] = _int(30)
    caller["calls"] = []
    del caller["done"][0]["calls"]
    renamed["parameters"][0]["keyword_only"] = True
    loop.run(second, data, frame_of(data), continues_run_id=first)
    assert loop.functions_asked(second) == names[1:]
    assert "case_add_two" in loop.call(second, "add_two").prompt
    assert "Calls to add_one are forbidden." in loop.call(second, "add_three").prompt
    state = loop.row(second)["run"]
    assert state["ready"] == [helper["name"]]
    assert state["tries"] == 0
    outputs = loop.tests(second)
    assert not any("return add_one(value) + 2" in t.module_source for t in outputs)
    assert not any("return value + 4" in t.module_source for t in outputs)
    assert any("return value + 2" in t.module_source for t in outputs)
    assert loop.seen.index(outputs[-1]) < loop.seen.index(loop.calls(second)[0])
    count = len(loop.calls(second))
    loop.send(loop.read_answers[-1])
    assert len(loop.calls(second)) == count
    assert loop.row(second)["run"] == state


def test_read_result_cannot_make_an_open_pass_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    first, second = uuid4(), uuid4()
    data = _additions(["add_one"])
    loop.run(first, data, frame_of(data))
    # The row's index says completed, but the run inside it is still waiting.
    previous = loop.row(first)
    previous["state"] = "COMPLETED"
    loop.rows[job_key_of(first)] = json.dumps(previous)
    loop.run(second, data, frame_of(data), continues_run_id=first)
    assert not loop.calls(second)
    (refusal,) = loop.ends(second)
    assert refusal.outcome is EnumRunOutcome.REFUSED
    assert "open" in refusal.error
    assert loop.row(first) == previous


def test_refused_continuation_does_not_lose_inherited_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    data = _additions(["add_one", "add_two"])
    first, second = uuid4(), uuid4()
    loop.run(first, data, frame_of(data), token_budget=2)
    loop.answer(loop.call(first, "add_one"), "return value + 1")
    loop.answer(loop.call(first, "add_two"), "return 0")
    loop.run(second, data, frame_of(data), continues_run_id=first)
    assert loop.functions_asked(second) == ["add_two"]
    stored = loop.row(second)
    stored["run"]["phase"] = None
    loop.rows[job_key_of(second)] = json.dumps(stored)
    loop.answer(loop.call(second, "add_two"), "return value + 2")
    (refused,) = loop.ends(second)
    assert refused.outcome is EnumRunOutcome.REFUSED
    assert refused.continues_run_id == first
    assert refused.kept_functions == ("add_one",)
    assert (refused.total_tokens_in, refused.total_tokens_out) == (2, 2)
    assert (refused.tokens_in, refused.tokens_out) == (0, 0)
