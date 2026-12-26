# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rule of the function generation reducer, replayed on recorded events (OMN-28423)."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import ValidationError

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelCheckResult,
    ModelGenerationContract,
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelGenerationState,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    HandlerFunctionGenerationReducer,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    answer,
    contract,
    contract_data,
    run_request,
    run_tests,
    verdict,
)


class Run:
    """Drive the pure reducer and keep what it sent."""

    def __init__(self, max_tries: int | None = 3) -> None:
        self.reducer = HandlerFunctionGenerationReducer()
        self.limits = (
            None
            if max_tries is None
            else ModelFunctionGenerationOverlay(
                max_tries_without_progress=max_tries,
                max_unserved_calls=2,
                max_call_wait_seconds=60,
            )
        )
        self.state: ModelGenerationState | None = None
        self.sent: list[Any] = []

    def feed(self, message: Any) -> ModelGenerationReduceOutput:
        out = self.reducer.handle(
            ModelGenerationReduceInput(
                state=self.state,
                message=message,
                limits=self.limits,
            )
        )
        self.state = out.state
        self.sent.extend(out.emissions)
        return out

    def tasks(
        self, out: ModelGenerationReduceOutput
    ) -> dict[str, ModelDelegationRequest]:
        names = {
            e.task_correlation_id: e.function
            for e in out.emissions
            if isinstance(e, ModelGenerationTaskRequested)
        }
        return {
            names[e.correlation_id]: e
            for e in out.emissions
            if isinstance(e, ModelDelegationRequest)
        }

    def tests(self, out: ModelGenerationReduceOutput) -> list[ModelTestRunRequest]:
        return [e for e in out.emissions if isinstance(e, ModelTestRunRequest)]

    def answer(
        self, task: ModelDelegationRequest, body: str
    ) -> ModelGenerationReduceOutput:
        return self.feed(answer(task.correlation_id, body))

    def ended(self) -> list[ModelGenerationEnded]:
        return [e for e in self.sent if isinstance(e, ModelGenerationEnded)]


def start(max_tries: int | None = 3) -> tuple[Run, dict[str, ModelDelegationRequest]]:
    """The run started and every planted wrong body refused by its checks."""
    run = Run(max_tries)
    out = run.feed(run_request())
    for proof in run.tests(out):
        run.feed(run_tests(proof))
    return run, run.tasks(out)


def judged(
    run: Run, task: ModelDelegationRequest, body: str
) -> ModelGenerationReduceOutput:
    (test_run,) = run.tests(run.answer(task, body))
    return run.feed(run_tests(test_run))


def test_one_task_per_function_and_late_or_double_answers_change_nothing() -> None:
    run, tasks = start()
    assert sorted(tasks) == ["cart_total", "discounted", "line_total"]
    assert all(
        "def cart_total(prices: list[int], percent: int) -> int:" in t.prompt
        for t in tasks.values()
    )
    first = run.answer(tasks["line_total"], RIGHT["line_total"])
    assert first.emissions
    before = run.state
    again = run.answer(tasks["line_total"], "return 0")
    assert again.dropped
    assert not again.emissions
    assert run.state == before
    stray = run.feed(answer(run_request().correlation_id, "return 1"))
    assert stray.dropped
    assert run.state == before


def test_keeps_only_progress_and_closes_works_only_when_every_test_passes() -> None:
    run, tasks = start()
    out = judged(
        run, tasks["line_total"], "return price * quantity if quantity > 1 else 0"
    )
    assert run.state is not None
    assert run.state.gates["function:line_total"].passing == {"line_two"}
    repair = run.tasks(out)["line_total"]
    assert "line_one" in repair.prompt
    assert "def test_line_one" in repair.prompt
    kept = run.state.bodies["line_total"]
    out = judged(run, repair, "return 0")
    assert run.state.bodies["line_total"] == kept
    assert run.state.gates["function:line_total"].tries == 1
    assert not run.ended()


def test_keeps_only_progress_takes_an_equal_count_that_passes_the_asked_test() -> None:
    run, tasks = start()
    out = judged(run, tasks["discounted"], "return 150")
    assert run.state is not None
    assert run.state.gates["function:discounted"].passing == {"disc_none"}
    out = judged(run, run.tasks(out)["discounted"], "return 135")
    gate = run.state.gates["function:discounted"]
    assert gate.passing == {"disc_ten"}
    assert gate.tries == 0
    assert run.state.bodies["discounted"] == "return 135"


def _complete(run: Run, tasks: dict[str, ModelDelegationRequest]) -> None:
    queue = list(tasks.items())
    while queue and not run.ended():
        name, task = queue.pop(0)
        pending = run.tests(run.answer(task, RIGHT[name]))
        while pending:
            out = run.feed(run_tests(pending.pop(0)))
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())


def test_keeps_only_progress_until_every_level_passes_and_then_works() -> None:
    run, tasks = start()
    _complete(run, tasks)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.WORKS
    assert "def receipt" in end.module_source


def test_no_level_is_skipped_a_function_joins_only_after_it_passed_alone() -> None:
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], RIGHT["discounted"])
    out = judged(run, tasks["cart_total"], "return 135")
    assert not [t for t in run.tests(out) if t.level is EnumGenerationLevel.PART]
    out = judged(run, run.tasks(out)["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    assert part.level is EnumGenerationLevel.PART
    assert "def test_part_ten" in part.test_source


def test_no_level_is_skipped_a_part_fault_goes_down_with_a_new_failing_test() -> None:
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], RIGHT["discounted"])
    body = "return 135 if percent else 150"
    out = judged(run, tasks["cart_total"], body)
    (part,) = run.tests(out)
    out = run.feed(run_tests(part))
    assert not run.tasks(out), "no repair before the new lower test failed"
    (baseline,) = run.tests(out)
    assert baseline.level is EnumGenerationLevel.FUNCTION
    assert "part_ten" in baseline.check_ids
    out = run.feed(run_tests(baseline))
    assert "cart_total" in run.tasks(out)


def test_no_level_is_skipped_checks_that_accept_the_planted_body_refuse_the_run() -> (
    None
):
    run = Run()
    out = run.feed(run_request())
    proof = run.tests(out)[0]
    run.feed(verdict(proof))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED


@pytest.mark.parametrize(
    "fault", ["uncovered", "unknown_number", "no_check", "call", "untyped"]
)
def test_contract_without_done_is_refused_so_no_level_is_skipped(fault: str) -> None:
    data: Any = copy.deepcopy(contract_data())
    line = data["parts"][0]["functions"][0]
    if fault == "uncovered":
        line["requirements"].append({"number": 2, "text": "Never negative."})
    elif fault == "unknown_number":
        line["done"][0]["requirements"] = [1, 9]
    elif fault == "no_check":
        data["workflow"]["done"] = []
    elif fault == "call":
        line["calls"] = ["missing_function"]
    else:
        line["done"][0]["expected"] = {"type": "int", "value": {"a": 1}}
    with pytest.raises(ValidationError):
        ModelGenerationContract.model_validate(data)


def test_stuck_is_named_after_the_stored_limit_of_tries_without_progress() -> None:
    run, tasks = start(max_tries=2)
    out = judged(run, tasks["discounted"], "return 0")
    judged(run, run.tasks(out)["discounted"], "return 1")
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert end.function == "discounted"
    assert end.test.startswith("disc_")
    assert end.error


def test_stuck_is_named_an_unread_limit_refuses_the_run() -> None:
    run = Run(max_tries=None)
    out = run.feed(run_request())
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED


def test_stuck_is_named_apart_from_unserved_which_is_no_try() -> None:
    run, tasks = start(max_tries=1)
    out = run.answer(tasks["line_total"], "")
    assert run.state is not None
    (event,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert event.unserved
    assert event.tries == 0
    assert "function:line_total" not in run.state.gates
    run.answer(run.tasks(out)["line_total"], "")
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNSERVED


def test_no_level_is_skipped_a_part_waits_for_every_proof_and_function() -> None:
    run = Run()
    out = run.feed(run_request())
    tasks = run.tasks(out)
    for name in ("line_total", "discounted", "cart_total"):
        out = judged(run, tasks[name], RIGHT[name])
        assert not [t for t in run.tests(out) if t.level is EnumGenerationLevel.PART]


def test_an_answer_to_an_older_contract_is_dropped() -> None:
    run, tasks = start()
    (test_run,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    stale = verdict(test_run).model_copy(update={"contract_hash": "old"})
    assert run.feed(stale).dropped
    assert contract().digest() != "old"


def test_no_level_is_skipped_a_workflow_fault_goes_down_through_its_part() -> None:
    run, tasks = start()
    wrong = dict(
        RIGHT,
        receipt="return 'total 0' if percent == 50 else 'total ' + str(cart_total(prices, percent))",
    )
    queue = list(tasks.items())
    levels: list[tuple[str, str, tuple[str, ...]]] = []
    while queue and not run.ended():
        name, task = queue.pop(0)
        body = RIGHT[name] if "def test_flow_one" in task.prompt else wrong[name]
        pending = run.tests(run.answer(task, body))
        while pending:
            test_run = pending.pop(0)
            levels.append((test_run.level.value, test_run.item, test_run.check_ids))
            out = run.feed(run_tests(test_run))
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.WORKS
    first_fault = next(i for i, level in enumerate(levels) if level[0] == "workflow")
    after = levels[first_fault + 1 :]
    assert [level[0] for level in after] == ["function", "function", "part", "workflow"]
    assert "flow_one" in after[2][2]
    assert after[2][1] == "printing"


def test_stuck_is_named_apart_from_a_vetoed_answer_which_is_neither_try_nor_kept() -> (
    None
):
    run, tasks = start(max_tries=1)
    vetoed = answer(tasks["line_total"].correlation_id, RIGHT["line_total"])
    out = run.feed(vetoed.model_copy(update={"failure_reason": "quality_veto"}))
    (event,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert event.unserved == "quality_veto"
    assert not run.tests(out)
    assert run.state is not None
    assert "line_total" not in run.state.bodies


def _limits_for_run() -> ModelFunctionGenerationOverlay:
    return ModelFunctionGenerationOverlay(
        max_tries_without_progress=3,
        max_unserved_calls=2,
        max_call_wait_seconds=60,
    )


def _start(data: dict[str, Any]) -> ModelGenerationReduceOutput:
    request = run_request().model_copy(
        update={"contract": ModelGenerationContract.model_validate(data)}
    )
    return HandlerFunctionGenerationReducer().handle(
        ModelGenerationReduceInput(
            state=None, message=request, limits=_limits_for_run()
        )
    )


def _feed(
    out: ModelGenerationReduceOutput, message: Any
) -> ModelGenerationReduceOutput:
    return HandlerFunctionGenerationReducer().handle(
        ModelGenerationReduceInput(state=out.state, message=message)
    )


def test_a_stand_in_without_a_value_refuses_the_run_and_costs_no_try() -> None:
    started = _start(contract_data())
    task = next(e for e in started.emissions if isinstance(e, ModelDelegationRequest))
    judged = _feed(started, answer(task.correlation_id, "return 0"))
    (run,) = [e for e in judged.emissions if isinstance(e, ModelTestRunRequest)]
    missing = "LookupError: no stand-in value for line_total[7, 7]"
    reply = run_tests(run).model_copy(
        update={
            "results": tuple(
                ModelCheckResult(check_id=c, passed=False, error=missing)
                for c in run.check_ids
            )
        }
    )
    ended = _feed(judged, reply)
    (end,) = [e for e in ended.emissions if isinstance(e, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.error == "no stand-in value for line_total[7, 7]"
    assert not any(isinstance(e, ModelGenerationVerdict) for e in ended.emissions)
    assert not any(isinstance(e, ModelDelegationRequest) for e in ended.emissions)


def test_an_import_line_that_does_not_import_refuses_before_any_model_call() -> None:
    line = "from no_such_module_here import Thing"
    started = _start({**contract_data(), "imports": [line]})
    assert not any(isinstance(e, ModelDelegationRequest) for e in started.emissions)
    (run,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    ended = _feed(started, run_tests(run))
    (end,) = ended.emissions
    assert isinstance(end, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert line in end.error


def test_import_lines_that_import_are_written_into_every_module() -> None:
    line = "from math import floor"
    started = _start({**contract_data(), "imports": [line]})
    (run,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    going = _feed(started, run_tests(run))
    modules = [
        e.module_source for e in going.emissions if isinstance(e, ModelTestRunRequest)
    ]
    assert modules
    assert all(line in m for m in modules)
    assert any(isinstance(e, ModelDelegationRequest) for e in going.emissions)


@pytest.mark.parametrize(
    "line", ["import os; os.remove('x')", "x = 1", "from __future__ import braces"]
)
def test_a_line_that_is_not_one_import_is_refused(line: str) -> None:
    with pytest.raises(ValidationError):
        ModelGenerationContract.model_validate({**contract_data(), "imports": [line]})


def _tick(seconds: int) -> ModelRuntimeTick:
    now = AT + timedelta(seconds=seconds)
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=seconds,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def test_a_call_nobody_answers_ends_the_run_as_unserved() -> None:
    run = Run()
    run.feed(run_request())
    assert run.state is not None
    first = set(run.state.pending)
    assert not run.feed(_tick(0)).emissions
    assert not run.feed(_tick(59)).emissions
    again = run.feed(_tick(60))
    assert any(
        isinstance(e, ModelGenerationVerdict) and "no answer" in e.unserved
        for e in again.emissions
    )
    assert run.state is not None
    assert not first & set(run.state.pending)
    for seconds in (61, 121, 182):
        run.feed(_tick(seconds))
    assert run.state is not None
    assert run.state.outcome is EnumRunOutcome.UNSERVED
    ended = [e for e in run.sent if isinstance(e, ModelGenerationEnded)]
    assert len(ended) == 1


def test_a_call_is_stamped_with_the_latest_tick_not_the_run_start() -> None:
    """Delegation expires a request emitted long before it arrives, so a late call must not carry the start time."""
    run = Run()
    run.feed(run_request())
    run.feed(_tick(1000))
    again = run.feed(_tick(1060))
    sent = [e for e in again.emissions if isinstance(e, ModelDelegationRequest)]
    assert sent
    assert {e.emitted_at for e in sent} == {AT + timedelta(seconds=1060)}
