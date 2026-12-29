# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run survives a restart of the loop's reducer and orchestrator (OMN-28423).

The limits are those of ``loop_bus.limits``; in a runtime they are read from the settings
store. The plant "the state lives in the process" turns
``test_a_stopped_run_continues_with_only_the_functions_that_had_not_passed`` red: after the
restart the answers find no run, so no end event comes.
"""

from __future__ import annotations

from typing import Any

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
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
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus, tick
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    answer,
    run_request,
    run_tests,
)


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
