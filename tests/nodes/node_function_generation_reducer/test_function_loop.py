# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rule of the function generation reducer, replayed on recorded events (OMN-28423)."""

from __future__ import annotations

import copy
import json
import re
import textwrap
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import TypeAdapter, ValidationError

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumCheckFailure,
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationCheckDue,
    ModelGenerationContract,
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelGenerationRow,
    ModelGenerationRunAdmitted,
    ModelGenerationState,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
    ModelTypedValue,
    ModelTypeIdentity,
    job_key_of,
)
from omnimarket.models.function_generation.model_messages import ModelGateState
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers.handler_function_generation_orchestrator import (
    HandlerFunctionGenerationOrchestrator,
    load_limits,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    HandlerFunctionGenerationReducer,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    handler_function_generation_reducer as reducer_module,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    handler_function_generation_reducer as render,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    StateIoCodec,
    forbidden_construct,
    proven_by,
    reaching,
    sent_code,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    HandlerFunctionGenerationTest,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    answer,
    behaviour,
    contract,
    contract_data,
    frame_of,
    pinned,
    request_for,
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
                max_test_wait_seconds=600,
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


def proofs(run: Run, out: ModelGenerationReduceOutput) -> ModelGenerationReduceOutput:
    """Run every planted wrong version of ``out`` and return what the last one led to."""
    for proof in run.tests(out):
        out = run.feed(run_tests(proof))
    return out


def start(
    max_tries: int | None = 3, data: Any = None
) -> tuple[Run, dict[str, ModelDelegationRequest]]:
    """The run started and every planted wrong body refused by its checks."""
    run = Run(max_tries)
    request = run_request() if data is None else request_for(data)
    return run, run.tasks(proofs(run, run.feed(request)))


def judged(
    run: Run, task: ModelDelegationRequest, body: str
) -> ModelGenerationReduceOutput:
    (test_run,) = run.tests(run.answer(task, body))
    return confirmed(run, run.feed(run_tests(test_run)))


def confirmed(
    run: Run, out: ModelGenerationReduceOutput
) -> ModelGenerationReduceOutput:
    """Answer every proof of a passed level's checks and return all that followed."""
    emissions = list(out.emissions)
    queue = run.tests(out)
    while queue:
        test_run = queue.pop(0)
        assert run.state is not None
        call = run.state.pending.get(str(test_run.correlation_id))
        if call is None or not getattr(call, "confirm", False):
            continue
        emissions.remove(test_run)
        after = run.feed(run_tests(test_run))
        emissions.extend(after.emissions)
        queue.extend(run.tests(after))
    return out.model_copy(update={"emissions": tuple(emissions)})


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


def test_keeps_only_progress_drops_an_equal_count_whose_set_was_seen() -> None:
    run, tasks = start()
    out = judged(run, tasks["discounted"], "return 150")
    out = judged(run, run.tasks(out)["discounted"], "return 135")
    judged(run, run.tasks(out)["discounted"], "return 150")
    assert run.state is not None
    gate = run.state.gates["function:discounted"]
    assert gate.passing == {"disc_ten"}
    assert gate.tries == 1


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
    assert end.outcome.value == "tests_passed"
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


def _in_place(data: Any) -> Any:
    """The cart's checks allow, by name, a body that computes in place and calls nothing."""
    for check in data["parts"][0]["functions"][2]["done"]:
        check["alternatives"] = [{"name": "computed_in_place", "calls": []}]
    return data


def test_no_level_is_skipped_a_part_fault_goes_down_with_a_new_failing_test() -> None:
    run, tasks = start(data=_in_place(_cart_data()))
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
    tasks = run.tasks(proofs(run, run.feed(run_request())))
    for name in ("line_total", "discounted"):
        out = judged(run, tasks[name], RIGHT[name])
        assert not [t for t in run.tests(out) if t.level is EnumGenerationLevel.PART]
    out = judged(run, tasks["cart_total"], RIGHT["cart_total"])
    assert [t for t in run.tests(out) if t.level is EnumGenerationLevel.PART]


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
            if not _is_proof(run, test_run):
                levels.append((test_run.level.value, test_run.item, test_run.check_ids))
            out = run.feed(run_tests(test_run))
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())
    (_end,) = run.ended()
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
        max_test_wait_seconds=600,
    )


def _start(data: dict[str, Any]) -> ModelGenerationReduceOutput:
    request = request_for(data)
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


def test_an_import_line_that_does_not_import_refuses_before_any_model_call() -> None:
    line = "from no_such_module_here import Thing"
    started = _start({**contract_data(), "imports": [line]})
    assert not any(isinstance(e, ModelDelegationRequest) for e in started.emissions)
    (run,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    ended = _feed(started, run_tests(run))
    said, end = ended.emissions
    assert isinstance(said, ModelGenerationVerdict)
    assert said.failed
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
    going = _proven(going)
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
    # The silent calls are tests: they end the run at the stored longest test wait, not by their number.
    for seconds in (61, 121, 182):
        run.feed(_tick(seconds))
    assert run.state is not None
    assert run.state.outcome is None
    run.feed(_tick(600))
    assert run.state is not None
    assert run.state.outcome is EnumRunOutcome.UNSERVED
    ended = [e for e in run.sent if isinstance(e, ModelGenerationEnded)]
    assert len(ended) == 1


def test_a_call_is_stamped_with_the_latest_tick_not_the_run_start() -> None:
    """Delegation expires a request emitted long before it arrives, so a late call must not carry the start time."""
    run = Run()
    proofs(run, run.feed(run_request()))
    run.feed(_tick(1000))
    again = run.feed(_tick(1060))
    sent = [e for e in again.emissions if isinstance(e, ModelDelegationRequest)]
    assert sent
    assert {e.emitted_at for e in sent} == {AT + timedelta(seconds=1060)}


def _cart_data() -> Any:
    return copy.deepcopy(contract_data())


def _answered(data: Any, function: str, body: str) -> ModelGenerationReduceOutput:
    """The reducer's reaction to the test verdict on one answer for ``function``."""
    started = _proven(_start(data))
    names = [
        e.function
        for e in started.emissions
        if isinstance(e, ModelGenerationTaskRequested)
    ]
    tasks = [e for e in started.emissions if isinstance(e, ModelDelegationRequest)]
    task = tasks[names.index(function)]
    judged = _feed(started, answer(task.correlation_id, body))
    (run,) = [e for e in judged.emissions if isinstance(e, ModelTestRunRequest)]
    return _feed(judged, run_tests(run))


def test_stated_calls_a_right_body_is_kept() -> None:
    out = _answered(_cart_data(), "cart_total", RIGHT["cart_total"])
    (seen,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert seen.failed == ()


def test_stated_calls_without_a_value_refuse_before_any_model_call() -> None:
    data = _cart_data()
    check = data["parts"][0]["functions"][2]["done"][0]
    check["calls"][0]["arguments"][0]["value"]["value"] = 7
    out = _start(data)
    assert not any(isinstance(e, ModelDelegationRequest) for e in out.emissions)
    (end,) = [e for e in out.emissions if isinstance(e, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.function == "line_total"
    assert "line_total(price=7, quantity=1)" in end.error


def test_stated_calls_an_unstated_call_is_a_wrong_try_that_names_it() -> None:
    body = "line_total(7, 7)\n" + RIGHT["cart_total"]
    out = _answered(_cart_data(), "cart_total", body)
    assert not any(isinstance(e, ModelGenerationEnded) for e in out.emissions)
    (again,) = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
    assert "unstated call line_total(price=7, quantity=7)" in again.prompt


def test_stated_calls_a_body_that_swallows_the_error_still_fails() -> None:
    body = (
        "try:\n    line_total(7, 7)\nexcept Exception:\n    pass\n"
        + RIGHT["cart_total"]
    )
    out = _answered(_cart_data(), "cart_total", body)
    (seen,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert set(seen.failed) == {"cart_ten", "cart_none"}


@pytest.mark.parametrize("fault", ["unwritten", "not_a_callee", "input_name"])
def test_stated_calls_must_be_written_and_match_the_signature(fault: str) -> None:
    data = _cart_data()
    check = data["parts"][0]["functions"][2]["done"][0]
    if fault == "unwritten":
        del check["calls"]
    elif fault == "not_a_callee":
        check["calls"][0]["function"] = "receipt"
    else:
        check["calls"][0]["arguments"][0]["name"] = "cost"
    with pytest.raises(ValidationError):
        ModelGenerationContract.model_validate(data)


_RECORDS = (
    "from tests.nodes.node_function_generation_reducer.generation_fixtures import"
)


def _typed(kind: str, value: object) -> dict[str, object]:
    return {"type": kind, "value": value}


def _record_data(
    value: object = None, result: str = "Priced", expected: object = None
) -> Any:
    """One function that takes a model and an enum and returns a named tuple."""
    item = {"name": "pen", "price": 3} if value is None else value
    check = {
        "id": "priced_one",
        "function": "priced",
        "requirements": [1],
        "arguments": [
            {"name": "item", "value": _typed("Item", item)},
            {"name": "kind", "value": _typed("Kind", "dear")},
        ],
        "expected": _typed(result, ["pen", True, 6] if expected is None else expected),
        "source": "rule",
    }
    spec = {
        "requirements": [{"number": 1, "text": "Double a dear price."}],
        "done": [{**check, "id": "level_one"}],
    }
    return {
        "task": "Price one item.",
        "imports": [f"{_RECORDS} Item, Kind, Priced"],
        "parts": [
            {
                "name": "one",
                "functions": [
                    {
                        "name": "priced",
                        "parameters": [
                            {"name": "item", "type": "Item"},
                            {"name": "kind", "type": "Kind"},
                        ],
                        "result": result,
                        "requirements": spec["requirements"],
                        "done": [check],
                        "wrong_body": "return None",
                    }
                ],
                "level": spec,
            }
        ],
        "workflow": {**spec, "done": [{**check, "id": "flow_one"}]},
        "runtime": {**spec, "done": [{**check, "id": "run_one"}]},
    }


def _proven(out: ModelGenerationReduceOutput) -> ModelGenerationReduceOutput:
    """Run the planted wrong versions ``out`` sent, to what the last one led to."""
    for proof in [e for e in out.emissions if isinstance(e, ModelTestRunRequest)]:
        out = _feed(out, run_tests(proof))
    return out


def _imported(data: Any) -> ModelGenerationReduceOutput:
    started = _start(data)
    assert not any(isinstance(e, ModelDelegationRequest) for e in started.emissions)
    (run,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    imported = _feed(started, run_tests(run))
    if imported.state is None or imported.state.outcome is not None:
        return imported
    return _proven(imported)


_PRICED = "return Priced(item.name, kind is Kind.DEAR, item.price * 2)"


def test_record_types_a_right_body_passes_and_the_prompt_shows_the_fields() -> None:
    imported = _imported(_record_data())
    (task,) = [e for e in imported.emissions if isinstance(e, ModelDelegationRequest)]
    assert "Item (model): name: str, price: int" in task.prompt
    assert "Priced (named tuple): name: str, taxed: bool, price: int" in task.prompt
    assert "Kind (enum): CHEAP='cheap', DEAR='dear'" in task.prompt
    judged = _feed(imported, answer(task.correlation_id, _PRICED))
    (run,) = [e for e in judged.emissions if isinstance(e, ModelTestRunRequest)]
    assert [r.passed for r in behaviour(run_tests(run))] == [True]


@pytest.mark.parametrize(
    "value", [{"name": "pen", "price": -1}, {"name": "pen", "price": "3"}]
)
def test_record_types_a_value_the_type_refuses_stops_before_any_call(
    value: object,
) -> None:
    ended = _imported(_record_data(value=value))
    assert not any(isinstance(e, ModelDelegationRequest) for e in ended.emissions)
    (end,) = [e for e in ended.emissions if isinstance(e, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "priced_one input item is not a Item" in end.error


@pytest.mark.parametrize(
    "body",
    [
        "return ('pen', True, 6)",
        "return Priced(item.name, 1, item.price * 2)",
    ],
)
def test_record_types_an_equal_result_of_another_type_fails(body: str) -> None:
    imported = _imported(_record_data())
    (task,) = [e for e in imported.emissions if isinstance(e, ModelDelegationRequest)]
    judged = _feed(imported, answer(task.correlation_id, body))
    (run,) = [e for e in judged.emissions if isinstance(e, ModelTestRunRequest)]
    assert [r.passed for r in behaviour(run_tests(run))] == [False]


def test_record_types_one_is_not_true() -> None:
    data = _record_data(result="bool", expected=True)
    imported = _imported(data)
    (task,) = [e for e in imported.emissions if isinstance(e, ModelDelegationRequest)]
    judged = _feed(imported, answer(task.correlation_id, "return 1"))
    (run,) = [e for e in judged.emissions if isinstance(e, ModelTestRunRequest)]
    assert [r.passed for r in behaviour(run_tests(run))] == [False]


def test_record_types_a_tuple_of_records_is_a_type() -> None:
    data = _record_data(result="tuple[Priced, ...]", expected=[["pen", True, 6]])
    imported = _imported(data)
    assert any(isinstance(e, ModelDelegationRequest) for e in imported.emissions)


@pytest.mark.parametrize("name", ["Missing", "dict", "list[Item]", "Item | None"])
def test_record_types_a_type_no_import_brings_in_is_refused(name: str) -> None:
    data = _record_data()
    data["parts"][0]["functions"][0]["parameters"][0]["type"] = name
    with pytest.raises(ValidationError):
        ModelGenerationContract.model_validate(data)


def test_record_types_a_result_type_left_out_of_the_imports_is_refused() -> None:
    data = _record_data()
    data["imports"] = [f"{_RECORDS} Item, Kind"]
    with pytest.raises(ValidationError, match="no import line brings in"):
        ModelGenerationContract.model_validate(data)


def test_record_types_an_expected_value_of_another_type_is_refused() -> None:
    data = _record_data()
    data["parts"][0]["functions"][0]["result"] = "int"
    with pytest.raises(ValidationError):
        ModelGenerationContract.model_validate(data)


@pytest.mark.parametrize("kept", [0, 1], ids=["empty", "partial"])
def test_keeps_only_progress_a_verdict_missing_a_required_test_is_no_verdict(
    kept: int,
) -> None:
    run, tasks = start()
    (test_run,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    full = verdict(test_run)
    out = run.feed(full.model_copy(update={"results": full.results[:kept]}))
    assert run.state is not None
    assert "line_total" not in run.state.ready
    (again,) = run.tests(out)
    assert again.check_ids == test_run.check_ids
    assert again.correlation_id != test_run.correlation_id
    confirmed(run, run.feed(run_tests(again)))
    assert run.state is not None
    assert "line_total" in run.state.ready


def test_an_import_test_that_passes_has_its_verdict_event() -> None:
    data = contract_data()
    data["imports"] = ["import math"]
    started = _start(data)
    (imports,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    out = _feed(started, run_tests(imports))
    said = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert [(v.item, v.failed) for v in said] == [("imports", ())]


def _is_proof(run: Run, test_run: ModelTestRunRequest) -> bool:
    assert run.state is not None
    call = run.state.pending.get(str(test_run.correlation_id))
    return bool(getattr(call, "confirm", False))


def _play(
    run: Run,
    tasks: dict[str, ModelDelegationRequest],
    body_of: Any,
) -> list[tuple[str, str, tuple[str, ...], tuple[str, ...]]]:
    """Answer every task with ``body_of(name, prompt)``; return each test run and what failed."""
    queue = list(tasks.items())
    seen: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []
    while queue and not run.ended():
        name, task = queue.pop(0)
        pending = run.tests(run.answer(task, body_of(name, task.prompt)))
        while pending and not run.ended():
            test_run = pending.pop(0)
            result = run_tests(test_run)
            failed = tuple(r.check_id for r in result.results if not r.passed)
            if not _is_proof(run, test_run):
                seen.append(
                    (test_run.level.value, test_run.item, test_run.check_ids, failed)
                )
            out = run.feed(result)
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())
    return seen


@pytest.mark.parametrize(
    "wrong",
    ["return missing_name", "raise RuntimeError('boom')"],
    ids=["missing_name", "crash"],
)
def test_only_its_own_failure_proves_a_crash_of_the_wrong_body_is_no_proof(
    wrong: str,
) -> None:
    data = _cart_data()
    data["parts"][0]["functions"][0]["wrong_body"] = wrong
    run, tasks = start(data=data)
    _play(run, tasks, lambda name, _prompt: RIGHT[name])
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.function == "line_total"
    assert end.test.startswith("line_")
    assert "gap of the contract" in end.error


def test_only_its_own_failure_proves_a_check_the_wrong_body_passes_is_a_gap() -> None:
    data = _cart_data()
    data["parts"][0]["functions"][1]["wrong_body"] = "return amount"
    run, tasks = start(data=data)
    _play(run, tasks, lambda name, _prompt: RIGHT[name])
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.test == "disc_none"


def test_only_its_own_failure_proves_a_declared_error_not_raised() -> None:
    data = _cart_data()
    line = data["parts"][0]["functions"][0]
    check = line["done"][2]
    del check["expected"]
    check["expected_error"] = "ValueError"
    line["errors"] = ["ValueError"]
    right = "if price == 50:\n    raise ValueError(price)\nreturn price * quantity"
    data["parts"][0]["level"]["done"][1]["arguments"][0]["value"]["value"] = [1, 2]
    run, tasks = start(data=data)
    out = judged(run, tasks["line_total"], right)
    assert not run.ended()
    assert run.state is not None
    assert "line_one_b" in run.state.proven
    assert out.emissions


def test_only_its_own_failure_proves_the_verdict_types_the_failure() -> None:
    run, tasks = start()
    (test_run,) = run.tests(run.answer(tasks["line_total"], "return 0"))
    assert {r.failure.value for r in behaviour(run_tests(test_run))} == {"assertion"}
    crashed = test_run.model_copy(
        update={"module_source": "def line_total(price, quantity):\n    return nope\n"}
    )
    assert {r.failure.value for r in behaviour(run_tests(crashed))} == {"error"}


@pytest.mark.parametrize(
    "body",
    [
        "return discounted(sum(prices), percent)",
        "total = sum(line_total(p, 1) for p in prices)\n"
        "return total - total * percent // 100",
        "line_total(100, 1)\n" + RIGHT["cart_total"],
        RIGHT["cart_total"].replace("return ", "discounted(150, percent)\nreturn "),
    ],
    ids=["left_out_line", "left_out_discount", "line_twice", "discount_twice"],
)
def test_stated_calls_must_happen_the_stated_number_of_times(body: str) -> None:
    out = _answered(_cart_data(), "cart_total", body)
    (seen,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert set(seen.failed) == {"cart_ten", "cart_none"}
    (again,) = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
    assert "calls differ from the stated ones" in again.prompt


def test_stated_calls_must_happen_on_the_stated_function_though_the_result_is_right() -> (
    None
):
    body = "return line_total(sum(prices) - sum(prices) * percent // 100, 1)"
    out = _answered(_cart_data(), "cart_total", body)
    (seen,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert set(seen.failed) == {"cart_ten", "cart_none"}


def test_stated_calls_must_happen_unless_the_contract_names_the_alternative() -> None:
    body = "return 135 if percent else 150"
    refused = _answered(_cart_data(), "cart_total", body)
    (seen,) = [e for e in refused.emissions if isinstance(e, ModelGenerationVerdict)]
    assert set(seen.failed) == {"cart_ten", "cart_none"}
    allowed = _answered(_in_place(_cart_data()), "cart_total", body)
    (seen,) = [e for e in allowed.emissions if isinstance(e, ModelGenerationVerdict)]
    assert seen.failed == ()


def _flow_on_the_cart() -> Any:
    """The workflow checks the cart, which the printing part calls; printing has its own input."""
    data = _cart_data()
    data["workflow"]["done"][0].update(
        function="cart_total",
        expected={"type": "int", "value": 10},
    )
    data["parts"][1]["level"]["done"][0].update(
        arguments=[
            {"name": "prices", "value": {"type": "list[int]", "value": [300]}},
            {"name": "percent", "value": {"type": "int", "value": 10}},
        ],
        expected={"type": "str", "value": "total 270"},
    )
    return data


_FLOW_WRONG = RIGHT["cart_total"] + " if prices != [10, 10] else 0"


def test_dependants_are_tested_again_after_a_repair_and_before_the_workflow() -> None:
    run, tasks = start(data=_flow_on_the_cart())
    seen = _play(
        run,
        tasks,
        lambda name, prompt: (
            _FLOW_WRONG
            if name == "cart_total" and "def test_flow_one" not in prompt
            else RIGHT[name]
        ),
    )
    (end,) = run.ended()
    first_fault = next(i for i, s in enumerate(seen) if s[0] == "workflow")
    after = [s for s in seen[first_fault + 1 :] if s[1] != "cart_total"]
    assert [(s[0], s[1]) for s in after] == [
        ("part", "pricing"),
        ("part", "printing"),
        ("workflow", "workflow"),
    ]
    repaired = [s for s in seen[first_fault + 1 :] if s[1] == "cart_total"]
    assert all({"cart_ten", "cart_none"} <= set(s[2]) for s in repaired)
    assert end.outcome.value == "tests_passed"


def test_dependants_are_tested_again_a_repair_that_breaks_another_part_is_caught_there() -> (
    None
):
    breaks = RIGHT["cart_total"] + " if prices != [300] else 999"
    run, tasks = start(data=_flow_on_the_cart())
    seen = _play(
        run,
        tasks,
        lambda name, prompt: (
            breaks
            if name == "cart_total" and "def test_flow_one" in prompt
            else _FLOW_WRONG
            if name == "cart_total"
            else RIGHT[name]
        ),
    )
    caught = next(i for i, s in enumerate(seen) if s[1] == "printing" and s[3])
    assert [s[0] for s in seen[:caught]].count("workflow") == 1
    assert "print_one" in seen[caught][3]


def _verdict_for(end: ModelGenerationEnded, **changes: Any) -> Any:
    from omnimarket.models.function_generation import ModelRuntimeVerdict

    fields = {
        "run_id": end.run_id,
        "artifact_digest": end.artifact_digest,
        "contract_digest": end.contract_hash,
        "check_revision": end.check_revision,
        "child_obligations": end.child_obligations,
        "passed": True,
    }
    return ModelRuntimeVerdict.model_validate(fields | changes)


def test_works_needs_runtime_proof_and_the_loop_alone_says_tests_passed() -> None:
    run, tasks = start()
    _complete(run, tasks)
    (end,) = run.ended()
    assert end.outcome.value == "tests_passed"
    from omnimarket.models.function_generation import run_reading

    assert end.artifact_digest
    assert end.check_revision
    assert "runtime:run_one" in end.child_obligations
    assert run_reading(end, []) == "tests_passed"
    good = _verdict_for(end)
    assert run_reading(end, [good]) == "works"
    assert run_reading(end, [good, good]) == "works"


@pytest.mark.parametrize(
    "key",
    [
        "run_id",
        "artifact_digest",
        "contract_digest",
        "check_revision",
        "child_obligations",
        "passed",
    ],
)
def test_works_needs_runtime_proof_of_this_very_artifact(key: str) -> None:
    from omnimarket.models.function_generation import run_reading

    run, tasks = start()
    _complete(run, tasks)
    (end,) = run.ended()
    other: Any = {
        "run_id": uuid4(),
        "child_obligations": end.child_obligations[:-1],
        "passed": False,
    }.get(key, "older")
    assert run_reading(end, [_verdict_for(end, **{key: other})]) == "tests_passed"


def test_works_needs_runtime_proof_a_run_that_did_not_pass_never_reads_works() -> None:
    from omnimarket.models.function_generation import run_reading

    run, tasks = start(max_tries=1)
    judged(run, tasks["discounted"], "return 0")
    (end,) = run.ended()
    assert run_reading(end, [_verdict_for(end)]) == "stuck"


def test_dependants_are_tested_again_and_a_part_that_falls_again_is_stuck() -> None:
    breaks = RIGHT["cart_total"] + " if prices != [300] else 999"
    run, tasks = start(max_tries=1, data=_flow_on_the_cart())
    _play(
        run,
        tasks,
        lambda name, prompt: (
            breaks
            if name == "cart_total" and "def test_flow_one" in prompt
            else _FLOW_WRONG
            if name == "cart_total"
            else RIGHT[name]
        ),
    )
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert end.item == "printing"
    assert end.test == "print_one"


def test_only_its_own_failure_proves_and_a_row_of_the_older_rule_is_proven_again() -> (
    None
):
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], RIGHT["discounted"])
    assert run.state is not None
    # The older rule stored function names where the ids of proven checks are now.
    run.state = ModelGenerationState.model_validate(
        run.state.model_dump() | {"proven": ["line_total", "discounted", "cart_total"]}
    )
    _complete(run, {"cart_total": tasks["cart_total"]})
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert run.state is not None
    assert {"line_two", "disc_ten", "cart_ten"} <= run.state.proven


def test_works_needs_runtime_proof_a_stored_row_that_said_works_says_tests_passed() -> (
    None
):
    run, tasks = start()
    _complete(run, tasks)
    assert run.state is not None
    old = ModelGenerationState.model_validate(
        run.state.model_dump() | {"outcome": "works"}
    )
    assert old.outcome is EnumRunOutcome.TESTS_PASSED


def test_only_its_own_failure_proves_and_only_what_the_right_body_passed() -> None:
    failed = {"a": "assertion", "b": "error", "c": "timeout", "d": "assertion"}
    assert proven_by(frozenset({"a", "b", "c", "e"}), failed) == {"a"}


def test_dependants_are_tested_again_through_every_step_of_the_calls() -> None:
    calls = {"a": [], "b": ["a"], "c": ["b"], "d": ["e"], "e": ["d"]}
    assert reaching("a", calls) == {"a", "b", "c"}
    assert reaching("d", calls) == {"d", "e"}


def test_keeps_only_progress_drops_an_equal_count_without_the_asked_test() -> None:
    run, tasks = start()
    out = judged(
        run, tasks["line_total"], "return price * quantity if quantity > 1 else 0"
    )
    repair = run.tasks(out)["line_total"]
    assert run.state is not None
    assert run.state.gates["function:line_total"].asked == {"line_one": 1}
    out = judged(run, repair, "return 50 if price == 50 else 0")
    gate = run.state.gates["function:line_total"]
    assert gate.passing == {"line_two"}
    assert gate.tries == 1
    (again,) = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
    assert "def test_line_one" in again.prompt
    assert "Its error: AssertionError" in again.prompt


class _Store:
    """A settings store that holds the given record, or none."""

    def __init__(self, document: dict[str, int] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if self.document is None:
            return None
        return {"overlay_id": overlay_id, "revision": 1, "document": self.document}


def test_stuck_is_named_by_the_limit_the_settings_store_holds() -> None:
    held = {
        "max_tries_without_progress": 7,
        "max_unserved_calls": 5,
        "max_call_wait_seconds": 11,
        "max_test_wait_seconds": 90,
    }
    read = load_limits({}, store=_Store(held))
    assert read is not None
    assert read.model_dump() == held
    assert load_limits({}, store=_Store(None)) is None


def test_only_its_own_failure_proves_and_a_timeout_is_not_an_assertion() -> None:
    data = _cart_data()
    data["parts"][0]["functions"][0]["wrong_body"] = "while True:\n    pass"
    run = Run()
    out = run.feed(request_for(data))
    planted = next(t for t in run.tests(out) if t.item == "line_total")
    # The test run alone: the type check shares the limit and would not finish in it.
    planted = planted.model_copy(
        update={
            "type_sources": (),
            "check_ids": tuple(c for c in planted.check_ids if c != TYPE_CHECK),
        }
    )
    runner = HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=2)
    )
    results = runner.handle(planted).results
    assert {r.failure.value for r in results} == {"timeout"}
    assert not proven_by(
        frozenset(planted.check_ids), {r.check_id: r.failure for r in results}
    )


@pytest.mark.parametrize("level", ["part", "workflow", "runtime"])
def test_stated_calls_must_happen_so_a_level_that_asserts_none_states_none(
    level: str,
) -> None:
    data = _cart_data()
    spec = data["parts"][0]["level"] if level == "part" else data[level]
    spec["done"][0]["calls"] = []
    with pytest.raises(ValidationError, match="states calls"):
        ModelGenerationContract.model_validate(data)


@pytest.mark.parametrize("level", ["part", "workflow", "runtime"])
def test_contract_without_done_is_refused_for_every_level_above(level: str) -> None:
    data = contract_data()
    if level == "part":
        data["parts"][0]["level"]["done"] = []
    elif level == "workflow":
        data["workflow"]["done"] = []
    else:
        data["runtime"]["done"] = []
    with pytest.raises(ValidationError, match="has no check"):
        ModelGenerationContract.model_validate(data)


def test_one_task_per_function_holds_every_signature_and_rule() -> None:
    _run, tasks = start()
    data = contract_data()
    functions: list[dict[str, Any]] = data["parts"][0]["functions"]
    assert sorted(tasks) == sorted(f["name"] for f in functions)
    for function in functions:
        prompt = tasks[function["name"]].prompt
        assert f"def {function['name']}(" in prompt
        for requirement in function["requirements"]:
            assert f"{requirement['number']}. {requirement['text']}" in prompt


def test_stuck_is_named_because_the_orchestrator_reads_the_store_by_default() -> None:
    assert (
        HandlerFunctionGenerationOrchestrator.__init__.__kwdefaults__["limits"]
        is load_limits
    )


def test_one_task_per_function_is_judged_by_every_test_of_the_request() -> None:
    run = Run()
    out = run.feed(run_request())
    tests = run.tests(out)
    for function in contract_data()["parts"][0]["functions"]:
        matching = [t for t in tests if t.item == function["name"]]
        assert len(matching) == 1
        assert set(matching[0].check_ids) - {TYPE_CHECK} == {
            c["id"] for c in function["done"]
        }
    run, tasks = start()
    for function in contract_data()["parts"][0]["functions"]:
        name = function["name"]
        (judging,) = run.tests(run.answer(tasks[name], RIGHT[name]))
        assert set(judging.check_ids) - {TYPE_CHECK} == {
            c["id"] for c in function["done"]
        }


def test_works_needs_runtime_proof_a_late_verdict_of_an_older_artifact_promotes_nothing() -> (
    None
):
    run, tasks = start()
    _complete(run, tasks)
    (end,) = run.ended()
    assert isinstance(end, ModelGenerationEnded)
    from omnimarket.models.function_generation import run_reading

    failed = _verdict_for(end, passed=False)
    late = _verdict_for(end, artifact_digest="older")
    assert run_reading(end, [failed, late]) == "tests_passed"


# Repair order (AC14). Each case is worked out by hand from the cart contract.
# part_ten asks cart_total([200], 10) == 180; part_two asks cart_total([1, 2], 0) == 3.
# line_total passes its own checks but returns no int at price 200.
_HELPER_NO_INT = "return price * quantity if price != 200 else None"
_HELPER_MISSING = (
    "return price * quantity if price != 200 else __import__('no_such_dependency')"
)
_HELPER_SILENT = "return price * quantity if price != 200 else 0"
# Passes cart_total's own checks and calls nothing for part_two's cart.
_CALLER_WRONG = "if prices == [1, 2]:\n    return 0\n" + RIGHT["cart_total"]
# Three wrong line_total bodies: they fail {line_one, line_one_b}, {line_two, line_one}
# and {line_two, line_one_b}.
_A = "return price * quantity if quantity > 1 else 0"
_B = "return 50 if price == 50 else 0"
_C = "return 100 if price == 100 else 0"


def _to_the_part(
    bodies: dict[str, str], max_tries: int = 3
) -> tuple[Run, ModelGenerationReduceOutput]:
    """Answer the pricing functions, then run the part test once; return what followed."""
    run, tasks = start(max_tries, data=_in_place(_cart_data()))
    for name in ("line_total", "discounted", "cart_total"):
        out = judged(run, tasks[name], bodies.get(name, RIGHT[name]))
    (part,) = run.tests(out)
    assert part.level is EnumGenerationLevel.PART
    return run, run.feed(run_tests(part))


def _repaired(run: Run, out: ModelGenerationReduceOutput) -> str:
    """The one function a level failure sends down: the item of its new lower test."""
    (baseline,) = run.tests(out)
    assert baseline.level is EnumGenerationLevel.FUNCTION
    return baseline.item


def test_repair_order_a_helper_is_repaired_before_the_caller_that_it_broke() -> None:
    run, out = _to_the_part({"line_total": _HELPER_NO_INT})
    assert _repaired(run, out) == "line_total"
    # The new test is the helper's own: the inputs it was called with, not the caller's check.
    assert any(
        c.startswith("gen_at_line_total_part_ten__")
        for c in run.tests(out)[0].check_ids
    )
    assert "part_ten" not in run.tests(out)[0].check_ids
    asked = run.feed(run_tests(run.tests(out)[0]))
    assert list(run.tasks(asked)) == ["line_total"]


def test_repair_order_the_assembled_job_is_tested_before_the_caller_is_touched() -> (
    None
):
    run, out = _to_the_part({"line_total": _HELPER_NO_INT, "cart_total": _CALLER_WRONG})
    assert _repaired(run, out) == "line_total"
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = judged(run, run.tasks(asked)["line_total"], RIGHT["line_total"])
    assert run.state is not None
    assert run.state.bodies["line_total"] == RIGHT["line_total"]
    (part,) = run.tests(out)
    assert part.level is EnumGenerationLevel.PART
    assert not run.tasks(out)
    out = run.feed(run_tests(part))
    assert _repaired(run, out) == "cart_total"
    assert run.state.bodies["line_total"] == RIGHT["line_total"]


def test_repair_order_a_wrong_caller_over_right_helpers_is_blamed() -> None:
    run, out = _to_the_part({"cart_total": _CALLER_WRONG})
    assert _repaired(run, out) == "cart_total"


@pytest.mark.parametrize("helper", [_HELPER_MISSING, _HELPER_SILENT])
def test_repair_order_what_cannot_be_judged_is_unassigned_with_no_model_call(
    helper: str,
) -> None:
    run, out = _to_the_part({"line_total": helper})
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert end.outcome.value == "unassigned"
    assert end.test == "part_ten"
    assert "line_total" in end.error


def _turns(run: Run, task: ModelDelegationRequest, *bodies: str) -> Any:
    """Give line_total the bodies in turn and return what followed the last."""
    out = None
    for body in bodies:
        out = judged(run, task, body)
        found = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
        task = found[0] if found else task
    return out


def _wholes(run: Run) -> list[ModelDelegationRequest]:
    return [
        e
        for e in run.sent
        if isinstance(e, ModelDelegationRequest) and "Write every function" in e.prompt
    ]


def _oscillating(
    *bodies: str, max_tries: int = 3
) -> tuple[Run, ModelGenerationReduceOutput]:
    run, tasks = start(max_tries)
    for name in ("discounted", "cart_total"):
        judged(run, tasks[name], RIGHT[name])
    return run, _turns(run, tasks["line_total"], *bodies)


_WHOLE = (
    "```python\n"
    + "".join(
        f"def {name}{signature}:\n    {RIGHT[name]}\n\n"
        for name, signature in (
            ("line_total", "(price, quantity)"),
            ("discounted", "(amount, percent)"),
            ("cart_total", "(prices, percent)"),
        )
    )
    + "```"
)


def test_repair_order_a_b_a_asks_once_for_the_whole_part_and_green_is_accepted() -> (
    None
):
    run, out = _oscillating(_A, _B, _A)
    (whole,) = _wholes(run)
    assert [e for e in out.emissions if isinstance(e, ModelDelegationRequest)] == [
        whole
    ]
    queue = run.tests(run.feed(answer(whole.correlation_id, _WHOLE)))
    # Bottom up: the part is tested only once every function of the answer has passed.
    assert {t.level for t in queue} == {EnumGenerationLevel.FUNCTION}
    more: dict[str, ModelDelegationRequest] = {}
    while queue and "printing" not in str(more):
        out = run.feed(run_tests(queue.pop(0)))
        queue.extend(run.tests(out))
        more.update(run.tasks(out))
    assert list(more) == ["receipt"]
    assert run.state is not None
    assert run.state.bodies["line_total"] == RIGHT["line_total"]
    assert run.state.whole_attempt == "changed"


def test_repair_order_a_b_c_is_no_oscillation() -> None:
    run, _out = _oscillating(_A, _B, _C)
    assert not _wholes(run)


def test_repair_order_the_same_count_of_other_checks_is_no_oscillation() -> None:
    run, _out = _oscillating(_A, _B, _C, max_tries=4)
    assert not _wholes(run)
    assert not run.ended()


def test_repair_order_the_limit_ends_the_run_before_a_whole_attempt() -> None:
    run, _out = _oscillating(_A, _B, _A, max_tries=2)
    assert not _wholes(run)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert end.whole_attempt == "not_used"


def test_repair_order_a_restart_does_not_repeat_the_whole_attempt() -> None:
    run, _out = _oscillating(_A, _B, _A, max_tries=8)
    assert run.state is not None
    run.state = ModelGenerationState.model_validate_json(run.state.model_dump_json())
    assert run.state.whole_attempt == "pending"
    (whole,) = _wholes(run)
    red = _WHOLE.replace(RIGHT["line_total"], "return 0")
    queue = run.tests(run.feed(answer(whole.correlation_id, red)))
    more: dict[str, ModelDelegationRequest] = {}
    while queue:
        out = run.feed(run_tests(queue.pop(0)))
        queue.extend(run.tests(out))
        more.update(run.tasks(out))
    assert run.state.whole_attempt == "rejected"
    assert run.state.bodies["line_total"] == _A
    run.state = ModelGenerationState.model_validate_json(run.state.model_dump_json())
    # Alternating further would repeat a question, which ends the run instead (OMN-28619).
    _turns(run, more["line_total"], _B, _A)
    assert len(_wholes(run)) == 1


def test_repair_order_a_helper_stays_repaired_when_its_caller_is_wrong_too() -> None:
    caller = RIGHT["cart_total"] + " + (1 if prices == [200] else 0)"
    # One try is allowed: the repaired helper must not count as a part that fell again.
    run, out = _to_the_part(
        {"line_total": _HELPER_NO_INT, "cart_total": caller}, max_tries=1
    )
    assert _repaired(run, out) == "line_total"
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = judged(run, run.tasks(asked)["line_total"], RIGHT["line_total"])
    out = run.feed(run_tests(run.tests(out)[0]))
    assert run.state is not None
    assert run.state.bodies["line_total"] == RIGHT["line_total"]
    # No check holds a value for discounted(200, 10), so the caller is not blamed on it.
    (end,) = run.ended()
    assert end.outcome.value == "unassigned"
    assert not run.tasks(out)


def test_repair_order_a_part_that_fails_in_circles_is_asked_whole() -> None:
    run, tasks = start(data=_in_place(_cart_data()))
    for name in ("line_total", "discounted"):
        judged(run, tasks[name], RIGHT[name])
    out = judged(run, tasks["cart_total"], _CALLER_WRONG)
    (part,) = run.tests(out)
    assert run.state is not None
    ids = "part_ten,part_two"
    gate = ModelGateState(
        level=EnumGenerationLevel.PART,
        item="pricing",
        history=(f"{ids}#part_two", f"{ids}#part_ten"),
    )
    run.state = run.state.model_copy(
        update={"gates": {**run.state.gates, "part:pricing": gate}}
    )
    out = run.feed(run_tests(part))
    assert not run.tests(out)
    (whole,) = _wholes(run)
    queue = run.tests(run.feed(answer(whole.correlation_id, _WHOLE)))
    more: dict[str, ModelDelegationRequest] = {}
    while queue and "receipt" not in more:
        out = run.feed(run_tests(queue.pop(0)))
        queue.extend(run.tests(out))
        more.update(run.tasks(out))
    assert list(more) == ["receipt"]
    assert run.state.whole_attempt == "changed"


@pytest.mark.parametrize(
    "body",
    [
        "import math\nreturn math.floor(price * quantity)",
        "from math import floor\nreturn floor(price * quantity)",
        "global seen\nreturn price * quantity",
        "return cart_total([price], 0) * quantity",
    ],
)
def test_repair_order_a_forbidden_construct_is_a_try_and_runs_no_test(
    body: str,
) -> None:
    run, tasks = start()
    out = run.answer(tasks["line_total"], body)
    assert not run.tests(out)
    assert list(run.tasks(out)) == ["line_total"]
    assert run.state is not None
    assert run.state.gates["function:line_total"].tries == 1


def test_repair_order_a_run_records_its_tries_tokens_and_whole_attempt() -> None:
    run, tasks = start(max_tries=2)
    for body in ("return 0", "return 1"):
        reply = answer(tasks["discounted"].correlation_id, body).model_copy(
            update={
                "prompt_tokens": 11,
                "completion_tokens": 3,
                "total_tokens": 14,
            }
        )
        (test_run,) = run.tests(run.feed(reply))
        out = run.feed(run_tests(test_run))
        tasks = run.tasks(out) or tasks
    (end,) = run.ended()
    assert (end.tries, end.tokens_in, end.tokens_out) == (2, 22, 6)
    assert end.whole_attempt == "not_used"


@pytest.mark.parametrize("restart", [False, True])
def test_repair_order_the_repair_of_one_check_reads_no_error_of_another(
    restart: bool,
) -> None:
    run, tasks = start()
    out = None
    task = tasks["line_total"]
    for _ in range(2):
        (test_run,) = run.tests(run.answer(task, "return 0"))
        errors = {"line_one": "MARKER-A", "line_one_b": "error of b"}
        result = verdict(test_run, tuple(errors))
        result = result.model_copy(
            update={
                "results": tuple(
                    r.model_copy(update={"error": errors.get(r.check_id, "")})
                    for r in result.results
                )
            }
        )
        if restart:
            assert run.state is not None
            run.state = ModelGenerationState.model_validate_json(
                run.state.model_dump_json()
            )
        out = run.feed(result)
        task = run.tasks(out)["line_total"]
    assert "def test_line_one_b" in task.prompt
    assert "Its error: error of b" in task.prompt
    assert "MARKER-A" not in task.prompt


def test_repair_order_the_same_failure_three_times_is_no_oscillation() -> None:
    run, _out = _oscillating(_A, _A, _A, max_tries=8)
    assert not _wholes(run)
    assert not run.ended()


def test_repair_order_the_whole_attempt_names_every_function_of_the_part() -> None:
    run, _out = _oscillating(_A, _B, _A)
    (whole,) = _wholes(run)
    assert "together: line_total, discounted, cart_total." in whole.prompt


def test_repair_order_a_helper_that_crashes_with_no_held_value_is_at_fault() -> None:
    crashing = "return price * quantity if price != 200 else 1 // 0"
    run, out = _to_the_part({"line_total": crashing})
    assert _repaired(run, out) == "line_total"


def test_repair_order_a_level_at_the_limit_is_stuck_and_asks_no_whole_part() -> None:
    run, out = _to_the_part({"cart_total": _CALLER_WRONG})
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = judged(run, run.tasks(asked)["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    assert run.state is not None
    # Two tries are spent and the part failed as A then B; this verdict is A again.
    ids = "part_ten,part_two"
    gate = run.state.gates["part:pricing"].model_copy(
        update={
            "tries": 2,
            "passing": frozenset({"part_two"}),
            "seen": frozenset({frozenset({"part_two"})}),
            "history": (f"{ids}#part_ten", f"{ids}#part_two"),
            # The blame belongs to the body kept with this state; a rejected verdict restores both.
            "blames": {"part_ten": '["caller","cart_total",0,"",{}]'},
        }
    )
    run.state = run.state.model_copy(
        update={"gates": {**run.state.gates, "part:pricing": gate}}
    )
    result = verdict(part, ("part_ten",))
    result = result.model_copy(
        update={
            "results": tuple(
                r
                if r.check_id == TYPE_CHECK
                else r.model_copy(update={"detail": '["caller","cart_total",0,"",{}]'})
                for r in result.results
            )
        }
    )
    run.feed(result)
    assert not _wholes(run)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert end.whole_attempt == "not_used"


# A to G of the repair order: a question holds only its own error, the deepest helper in contract order
# is asked first, a rejected whole attempt goes on or is named stuck, and the loop's own check is proven.

_MARKS = {
    c: f"MARK-{c} first\nMARK-{c} second"
    for c in ("line_one", "line_one_b", "line_two")
}


def _echoes(body: str) -> str:
    """A body that writes every error text into a comment, a docstring and a string."""
    lines = [line for text in _MARKS.values() for line in text.splitlines()]
    said = "".join(f"# {line}\n" for line in lines)
    text = "\\n".join(lines)
    return f'{said}"""{text}"""\n_note = "{text}"\n{body}'


def _errored(test_run: ModelTestRunRequest, failing: tuple[str, ...]) -> Any:
    result = verdict(test_run, failing)
    return result.model_copy(
        update={
            "results": tuple(
                r.model_copy(update={"error": "" if r.passed else _MARKS[r.check_id]})
                for r in result.results
            )
        }
    )


def _marks_outside_their_check(prompt: str) -> list[str]:
    shown = set(re.findall(r"def test_(\w+)", prompt))
    return [m for m in re.findall(r"MARK-(\w+)", prompt) if m not in shown]


def test_repair_order_no_question_holds_the_marker_of_another_check() -> None:
    run, tasks = start(max_tries=8)
    task = tasks["line_total"]
    sets = (("line_one", "line_one_b"), ("line_two", "line_one"))
    for turn in range(3):
        (test_run,) = run.tests(run.answer(task, _echoes(f"return {turn}")))
        assert run.state is not None
        run.state = ModelGenerationState.model_validate_json(
            run.state.model_dump_json()
        )
        out = run.feed(_errored(test_run, sets[turn % 2]))
        found = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
        task = found[0]
    (whole,) = _wholes(run)
    assert not re.findall(r"MARK-", whole.prompt)
    hostile = (
        "```python\n"
        + "".join(
            f"def {name}{sig}:\n"
            + textwrap.indent(_echoes("return 0"), "    ")
            + "\n\n"
            for name, sig in (
                ("line_total", "(price, quantity)"),
                ("discounted", "(amount, percent)"),
                ("cart_total", "(prices, percent)"),
            )
        )
        + "```"
    )
    queue = run.tests(run.feed(answer(whole.correlation_id, hostile)))
    while queue:
        queue.extend(run.tests(out := run.feed(run_tests(queue.pop(0)))))
    asked = [e for e in run.sent if isinstance(e, ModelDelegationRequest)]
    assert len(asked) > 4
    assert [_marks_outside_their_check(e.prompt) for e in asked] == [[]] * len(asked)


def _trace_blame(calls: list[Any]) -> Any:
    space: dict[str, Any] = {
        "_TypeAdapter": TypeAdapter,
        "_SPECS": {"shallow": 0, "outer": 0, "deep": 0},
    }
    exec(render._TRACE, space)
    return space["_blame"](calls)


def _seen(ok: bool | None, value: int = 0) -> tuple[Any, ...]:
    """A recorded call: ``ok`` None has no held value and a right type."""
    held = [] if ok is None else [((("v", value),), lambda _r, _e, ok=ok: ok)]
    typed = _typed_stub(ok is None)
    return ((("v", value),), 0, None, held, typed)


def _typed_stub(result_fits: bool) -> Any:
    def check(_value: object) -> bool:
        return result_fits

    check.types = {"v": int}
    return check


def test_repair_order_the_deepest_failing_helper_of_all_branches_is_asked() -> None:
    deep = ("outer", _seen(None), [("deep", _seen(False), [])])
    found = _trace_blame([("shallow", _seen(False), []), deep])
    assert found[:3] == ("helper", "deep", 2)


def test_repair_order_two_helpers_of_one_depth_go_in_contract_order() -> None:
    # The caller calls discounted before line_total and again after it; the contract lists line_total first.
    caller = (
        "if prices == [200]:\n    discounted(200, percent)\n    line_total(200, 1)\n"
        "    return discounted(200, percent)\n" + RIGHT["cart_total"]
    )
    wrong = "if amount == 200:\n    return None\n" + RIGHT["discounted"]
    run, out = _to_the_part(
        {"line_total": _HELPER_NO_INT, "discounted": wrong, "cart_total": caller}
    )
    assert _repaired(run, out) == "line_total"


def _rejected_whole_of_a_part(
    content: str,
    max_tries: int,
    detail: str = '["helper","line_total",1,"",{"price":"200","quantity":"1"}]',
) -> tuple[Run, ModelGenerationReduceOutput | None]:
    run, out = _to_the_part({"cart_total": _CALLER_WRONG})
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = judged(run, run.tasks(asked)["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    assert run.state is not None
    ids = "part_ten,part_two"
    gate = run.state.gates["part:pricing"].model_copy(
        update={
            "tries": 0,
            "passing": frozenset({"part_two"}),
            "history": (f"{ids}#part_ten", f"{ids}#part_two"),
        }
    )
    run.state = run.state.model_copy(
        update={
            "gates": {**run.state.gates, "part:pricing": gate},
            "limits": run.state.limits.model_copy(
                update={"max_tries_without_progress": max_tries}
            ),
        }
    )
    result = verdict(part, ("part_ten",))
    result = result.model_copy(
        update={
            "results": tuple(
                r
                if r.check_id == TYPE_CHECK
                else r.model_copy(update={"detail": detail})
                for r in result.results
            )
        }
    )
    run.feed(result)
    (whole,) = _wholes(run)
    queue = run.tests(run.feed(answer(whole.correlation_id, content)))
    out = run.feed(run_tests(queue.pop(0))) if queue else None
    while queue:
        out = run.feed(run_tests(queue.pop(0)))
    assert run.state is not None
    assert run.state.whole_attempt == "rejected"
    return run, out


@pytest.mark.parametrize(
    "content", [_WHOLE.replace(RIGHT["line_total"], "return 0"), "no code at all"]
)
def test_repair_order_a_rejected_whole_part_goes_on_with_the_next_step(
    content: str,
) -> None:
    run, _out = _rejected_whole_of_a_part(content, max_tries=6)
    assert not run.ended()
    assert run.state is not None
    assert run.state.pending


@pytest.mark.parametrize(
    ("max_tries", "detail"),
    [(1, '["caller","cart_total",0,"",{}]'), (6, '["unassigned","x",0,"",{}]')],
)
def test_repair_order_a_rejected_whole_part_without_a_next_step_is_named_stuck(
    max_tries: int, detail: str
) -> None:
    run, _out = _rejected_whole_of_a_part(
        "no code at all", max_tries=max_tries, detail=detail
    )
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert (end.level, end.item, end.test) == (
        EnumGenerationLevel.PART,
        "pricing",
        "part_ten",
    )


def _to_workflow(max_tries: int) -> tuple[Run, ModelTestRunRequest]:
    run, tasks = start(max_tries)
    queue = list(tasks.items())
    while queue:
        name, task = queue.pop(0)
        pending = run.tests(run.answer(task, RIGHT[name]))
        while pending:
            test_run = pending.pop(0)
            if test_run.level is EnumGenerationLevel.WORKFLOW:
                return run, test_run
            out = run.feed(run_tests(test_run))
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())
    raise AssertionError("the workflow was not tested")


@pytest.mark.parametrize("max_tries", [1, 6])
def test_repair_order_a_rejected_whole_workflow_goes_on_or_is_named_stuck(
    max_tries: int,
) -> None:
    run, test_run = _to_workflow(max_tries)
    assert run.state is not None
    gate = ModelGateState(
        level=EnumGenerationLevel.WORKFLOW,
        item="workflow",
        history=("flow_one,run_one#flow_one", "flow_one,run_one#"),
    )
    run.state = run.state.model_copy(
        update={"gates": {**run.state.gates, "workflow:workflow": gate}}
    )
    result = verdict(test_run, ("flow_one",))
    result = result.model_copy(
        update={
            "results": tuple(
                r
                if r.check_id == TYPE_CHECK
                else r.model_copy(update={"detail": '["caller","receipt",0,"",{}]'})
                for r in result.results
            )
        }
    )
    run.feed(result)
    (whole,) = _wholes(run)
    assert "together: receipt." in whole.prompt
    run.feed(answer(whole.correlation_id, "no code at all"))
    if max_tries == 1:
        (end,) = run.ended()
        assert end.outcome is EnumRunOutcome.STUCK
        assert (end.level, end.item, end.test) == (
            EnumGenerationLevel.WORKFLOW,
            "printing",
            "flow_one",
        )
    else:
        assert not run.ended()
        assert run.state.pending


def test_repair_order_no_run_stands_open_without_waiting_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reducer_module._Run, "after_rejected", lambda *_a: None)
    run, _out = _rejected_whole_of_a_part("no code at all", max_tries=6)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.STUCK
    assert end.level is EnumGenerationLevel.PART
    assert "no work was waiting" in end.error


@pytest.mark.parametrize("wrong_value", ["None", "str(sum(prices))"])
def test_repair_order_a_value_of_the_wrong_type_from_the_caller_is_not_the_helpers(
    wrong_value: str,
) -> None:
    caller = (
        f"if prices == [1, 2]:\n    return discounted({wrong_value}, percent)\n"
        + RIGHT["cart_total"]
    )
    run, out = _to_the_part({"cart_total": caller})
    assert run.state is not None
    assert "discounted" not in run.state.added_checks
    assert _repaired(run, out) == "cart_total"


def test_repair_order_a_recorded_argument_of_the_wrong_type_never_crashes() -> None:
    run, tasks = start(data=_in_place(_cart_data()))
    for name in ("line_total", "discounted", "cart_total"):
        out = judged(run, tasks[name], RIGHT[name])
    (part,) = run.tests(out)
    result = verdict(part, ("part_ten",))
    detail = '["helper","discounted",1,"why",{"amount":"null","percent":"0"}]'
    result = result.model_copy(
        update={
            "results": tuple(
                r
                if r.check_id == TYPE_CHECK
                else r.model_copy(update={"detail": detail})
                for r in result.results
            )
        }
    )
    run.feed(result)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNASSIGNED


def _refusing_data() -> Any:
    data = _in_place(_cart_data())
    discounted = data["parts"][0]["functions"][1]
    discounted["errors"] = ["ValueError"]
    discounted["done"].append(
        {
            "id": "disc_negative",
            "function": "discounted",
            "requirements": [1],
            "arguments": [
                {"name": "amount", "value": {"type": "int", "value": -5}},
                {"name": "percent", "value": {"type": "int", "value": 10}},
            ],
            "expected_error": "ValueError",
            "source": "rule",
        }
    )
    return data


def test_repair_order_a_declared_error_for_a_refused_input_is_the_callers_fault() -> (
    None
):
    right = "if amount < 0:\n    raise ValueError(amount)\n" + RIGHT["discounted"]
    caller = (
        "if prices == [1, 2]:\n    return discounted(-5, 10)\n" + RIGHT["cart_total"]
    )
    run, tasks = start(data=_refusing_data())
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], right)
    out = judged(run, tasks["cart_total"], caller)
    (part,) = run.tests(out)
    out = run.feed(run_tests(part))
    assert run.state is not None
    assert "discounted" not in run.state.added_checks
    assert _repaired(run, out) == "cart_total"


def _to_the_boundary_proof() -> tuple[Run, ModelTestRunRequest]:
    run, out = _to_the_part({"line_total": _HELPER_NO_INT})
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = run.answer(run.tasks(asked)["line_total"], RIGHT["line_total"])
    queue = run.tests(run.feed(run_tests(run.tests(out)[0])))
    while queue:
        test_run = queue.pop(0)
        if any(
            c.startswith("gen_at_line_total_part_ten__") for c in test_run.check_ids
        ):
            return run, test_run
        queue.extend(run.tests(run.feed(run_tests(test_run))))
    raise AssertionError("the boundary check was never put to a wrong body")


def test_repair_order_the_boundary_check_is_proven_by_a_wrong_body() -> None:
    run, proof = _to_the_boundary_proof()
    result = run_tests(proof)
    assert [r.failure.value for r in result.results] == ["assertion"]
    run.feed(result)
    assert run.state is not None
    assert any(c.startswith("gen_at_line_total_part_ten__") for c in run.state.proven)


def test_repair_order_a_boundary_check_a_wrong_body_passes_does_not_count() -> None:
    run, proof = _to_the_boundary_proof()
    run.feed(verdict(proof))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.test.startswith("gen_at_line_total_part_ten__")


@pytest.mark.parametrize("restart", [False, True])
def test_repair_order_a_b_b_b_a_asks_once_for_the_whole_part(restart: bool) -> None:
    run, tasks = start(max_tries=8)
    for name in ("discounted", "cart_total"):
        judged(run, tasks[name], RIGHT[name])
    out = None
    task = tasks["line_total"]
    for body in (_A, _B, _B, _B, _A):
        if restart:
            assert run.state is not None
            run.state = ModelGenerationState.model_validate_json(
                run.state.model_dump_json()
            )
        out = judged(run, task, body)
        found = [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]
        task = found[0]
    assert len(_wholes(run)) == 1


def test_repair_order_a_b_b_b_a_on_the_last_try_asks_no_whole_part() -> None:
    run, _out = _oscillating(_A, _B, _B, _B, _A, max_tries=4)
    assert not _wholes(run)


def test_repair_order_the_shown_test_is_the_run_test() -> None:
    run, tasks = start()
    inlined = "return 135 if percent else 150"
    (test_run,) = run.tests(run.answer(tasks["cart_total"], inlined))
    result = run_tests(test_run)
    out = run.feed(result)
    task = run.tasks(out)["cart_total"]
    shown = re.search(r"Its source:\n(def test_.*?)\nIts error:", task.prompt, re.S)
    assert shown is not None
    assert shown[1].strip() in test_run.test_source


def test_repair_order_the_shown_test_names_every_allowed_way_of_calling() -> None:
    data = _in_place(_cart_data())
    check = data["parts"][0]["functions"][2]["done"][0]
    spec = ModelGenerationContract.model_validate(data).functions()
    text = render.one_test(spec["cart_total"].done[0], "module", spec)
    assert check["alternatives"]
    assert "stated one of {ways}" in text


def test_repair_order_the_code_sent_along_holds_nothing_a_check_wrote() -> None:
    body = (
        '# comment MARK\n"""doc MARK"""\nif x:\n    """inner MARK"""\n'
        "    raise ValueError(f'MARK {x}')\nreturn 'total ' + str(x) + 'MARK'"
    )
    sent = sent_code(body, '["total 135"]')
    assert "MARK" not in sent
    assert "'total '" in sent
    assert sent.startswith("if x:")
    assert sent_code("def broken(:", "") == ""
    assert sent_code('"""MARK"""', "") == ""
    assert sent_code("if x:\n    'MARK'\nreturn x", "") == "if x:\n    pass\nreturn x"


# -- ready before the first call (AC15) ----------------------------------------

_HERE = "from tests.nodes.node_function_generation_reducer.generation_fixtures import"


def _shelf_data(rule: str = "Return one finding with the reason contradiction.") -> Any:
    """The lost run of the wrong case: the closed list sits in a field of a field."""
    note = {"shelves": [{"reasons": ["contradiction"], "note": "n"}]}
    check = {
        "id": "audit_one",
        "function": "audit",
        "requirements": [1],
        "arguments": [{"name": "count", "value": _typed("int", 1)}],
        "expected": _typed("Audit", note),
        "source": "rule",
    }
    spec = {"requirements": [{"number": 1, "text": rule}], "done": [check]}
    function = {
        "name": "audit",
        "parameters": [{"name": "count", "type": "int"}],
        "result": "Audit",
        "requirements": spec["requirements"],
        "done": [check],
        "wrong_body": "return None",
    }
    return {
        "task": "Audit a shelf.",
        "imports": [f"{_HERE} Audit, EnumShelfReason, Shelf"],
        "parts": [
            {
                "name": "one",
                "functions": [function],
                "level": spec | {"done": [{**check, "id": "level_one"}]},
            }
        ],
        "workflow": spec | {"done": [{**check, "id": "flow_one"}]},
        "runtime": spec | {"done": [{**check, "id": "run_one"}]},
    }


def _weak_data(*wrong: str) -> Any:
    """The lost run of the weak check: ``disc_none`` passes the wrong body ``return amount``."""
    data = _cart_data()
    function = data["parts"][0]["functions"][1]
    function["wrong_body"] = wrong[0]
    function["more_wrong_bodies"] = list(wrong[1:])
    return data


def _asked(out: ModelGenerationReduceOutput) -> list[ModelDelegationRequest]:
    return [e for e in out.emissions if isinstance(e, ModelDelegationRequest)]


def _ran(data: Any) -> tuple[Run, list[ModelGenerationReduceOutput]]:
    """The run of ``data`` through its imports and proofs, every step kept."""
    run = Run()
    steps = [run.feed(request_for(data))]
    queue = run.tests(steps[0])
    while queue and not run.ended():
        steps.append(run.feed(run_tests(queue.pop(0))))
        queue.extend(run.tests(steps[-1]))
    return run, steps


def test_ready_before_first_call_shows_every_member_of_a_list_in_a_record_field() -> (
    None
):
    _run, steps = _ran(_shelf_data())
    (task,) = _asked(steps[-1])
    assert (
        "EnumShelfReason (enum): CONTRADICTION='contradiction', MISSING='missing'"
        in task.prompt
    )
    assert task.prompt.count("EnumShelfReason (enum):") == 1
    assert "Shelf (model): reasons: " in task.prompt


def test_ready_before_first_call_shows_a_list_the_imports_name() -> None:
    data = _cart_data()
    data["imports"] = [f"{_HERE} Audit"]
    _run, steps = _ran(data)
    prompts = [t.prompt for t in _asked(steps[-1])]
    assert prompts
    assert all("MISSING='missing'" in p for p in prompts)


def test_ready_before_first_call_reads_the_lists_through_the_test_effect() -> None:
    data = _cart_data()
    data["imports"] = [
        "from omnimarket.models.function_generation import ModelCheckResult"
    ]
    run = Run()
    out = run.feed(request_for(data))
    runner = HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=60)
    )
    run.feed(runner.handle(run.tests(out)[0]))
    assert run.state is not None
    records = run.state.records
    assert any(r.startswith("ModelCheckResult (model): ") for r in records)
    (listed,) = [r for r in records if r.startswith("EnumCheckFailure (enum): ")]
    assert "ASSERTION='assertion', ERROR='error'" in listed


def test_ready_before_first_call_refuses_a_type_it_cannot_read() -> None:
    data = _cart_data()
    data["imports"] = [f"{_HERE} Unreadable"]
    run, steps = _ran(data)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "Unreadable cannot be read" in end.error
    assert not [t for step in steps for t in _asked(step)]


def test_ready_before_first_call_refuses_a_list_no_import_brings_in() -> None:
    data = _cart_data()
    data["parts"][0]["functions"][0]["requirements"][0]["text"] = (
        "Give exactly one reason of EnumShelfReason."
    )
    run, steps = _ran(data)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "EnumShelfReason" in end.error
    assert end.function == "line_total"
    assert not [t for step in steps for t in _asked(step)]


def test_ready_before_first_call_announces_what_the_judge_refuses() -> None:
    run, tasks = start()
    prompt = tasks["discounted"].prompt
    others = [n for n in contract().functions() if n != "discounted"]
    bodies = [
        "import os",
        "from os import sep",
        "global x",
        "nonlocal x",
        *(f"{name}()" for name in others),
    ]
    refusals = {forbidden_construct(b, "discounted", (), others) for b in bodies}
    assert "" not in refusals
    block = prompt.split("is refused without a test:\n")[1]
    said = set(re.findall(r"^[^\n]* (?:are|is) forbidden\.$", block, re.M))
    assert said == refusals
    cart = tasks["cart_total"].prompt
    assert "Calls to receipt are forbidden." in cart
    assert "Calls to line_total are forbidden." not in cart
    assert run.state is not None


def test_ready_before_first_call_asks_nothing_until_every_proof_returned() -> None:
    run = Run()
    out = run.feed(run_request())
    assert not _asked(out)
    waiting = run.tests(out)
    assert [t.item for t in waiting] == [
        "line_total",
        "discounted",
        "cart_total",
        "receipt",
    ]
    for proof in waiting[:-1]:
        assert not _asked(run.feed(run_tests(proof)))
    assert len(_asked(run.feed(run_tests(waiting[-1])))) == 3
    assert run.state is not None
    assert {"part_ten", "part_two", "print_one", "flow_one"} <= set(
        run.state.unproven_joined
    )
    assert not set(run.state.unproven_joined) & run.state.proven


def test_ready_before_first_call_refuses_a_weak_check_with_no_model_call() -> None:
    run, steps = _ran(_weak_data("return amount"))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert (end.function, end.test) == ("discounted", "disc_none")
    assert not [t for step in steps for t in _asked(step)]


@pytest.mark.parametrize("wrong", ["return missing_name", "raise RuntimeError('boom')"])
def test_ready_before_first_call_takes_no_crash_for_a_proof(wrong: str) -> None:
    run, steps = _ran(_weak_data(wrong))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.function == "discounted"
    assert not [t for step in steps for t in _asked(step)]


def test_ready_before_first_call_takes_any_of_several_wrong_versions() -> None:
    run, steps = _ran(_weak_data("return amount", "return 0"))
    assert not run.ended()
    assert len(_asked(steps[-1])) == 3
    assert run.state is not None
    assert {"disc_ten", "disc_none"} <= run.state.refuted


def test_ready_before_first_call_proves_a_joined_check_on_the_real_assembly() -> None:
    run, tasks = start()
    for name in ("line_total", "discounted"):
        judged(run, tasks[name], RIGHT[name])
    (lone,) = run.tests(run.answer(tasks["cart_total"], RIGHT["cart_total"]))
    (part,) = run.tests(run.feed(run_tests(lone)))
    (planted,) = run.tests(run.feed(run_tests(part)))
    assert planted.level is EnumGenerationLevel.PART
    assert RIGHT["line_total"] in planted.module_source
    assert "stand-in" not in planted.module_source
    run.feed(run_tests(planted))
    assert run.state is not None
    assert {"part_ten", "part_two"} <= run.state.proven


def _one_proof_out() -> tuple[Run, ModelTestRunRequest]:
    run = Run()
    waiting = run.tests(run.feed(run_request()))
    for proof in waiting[1:]:
        run.feed(run_tests(proof))
    return run, waiting[0]


def test_ready_before_first_call_a_doubled_or_late_proof_changes_nothing() -> None:
    run, last = _one_proof_out()
    assert len(_asked(run.feed(run_tests(last)))) == 3
    before = run.state
    again = run.feed(run_tests(last))
    assert again.dropped
    assert not again.emissions
    assert run.state == before


def test_ready_before_first_call_a_lost_proof_is_sent_again_then_named() -> None:
    run, lost = _one_proof_out()
    run.feed(_tick(1))
    out = run.feed(_tick(62))
    (again,) = run.tests(out)
    assert again.item == lost.item
    assert not _asked(out)
    assert run.feed(run_tests(lost)).dropped
    run.feed(_tick(63))
    run.feed(_tick(124))
    assert not run.ended()
    # A lost test is named once the stored longest test wait from the first tick is over.
    run.feed(_tick(601))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNSERVED
    assert end.function == "line_total"


def test_ready_before_first_call_a_proof_answered_late_lets_the_run_go_on() -> None:
    run, _lost = _one_proof_out()
    run.feed(_tick(1))
    (again,) = run.tests(run.feed(_tick(62)))
    assert len(_asked(run.feed(run_tests(again)))) == 3


def test_ready_before_first_call_keeps_the_error_of_the_code_it_shows() -> None:
    run, tasks = start(max_tries=5)
    out = judged(
        run, tasks["line_total"], "return price * quantity if quantity > 1 else 0"
    )
    assert run.state is not None
    kept = dict(run.state.gates["function:line_total"].errors)
    out = judged(run, run.tasks(out)["line_total"], "return price * quantity + 7000")
    prompt = run.tasks(out)["line_total"].prompt
    asked = re.search(r"Its source:\ndef test_(\w+)", prompt)
    assert asked
    shown = prompt.split("Its error: ")[1].split("\nAn answer that")[0]
    assert shown.strip() == kept[asked[1]].strip()


def test_ready_before_first_call_keeps_the_error_after_a_refused_form() -> None:
    run, tasks = start(max_tries=5)
    out = judged(
        run, tasks["line_total"], "return price * quantity if quantity > 1 else 0"
    )
    out = run.answer(run.tasks(out)["line_total"], "import os\nreturn 1")
    prompt = run.tasks(out)["line_total"].prompt
    shown = prompt.split("Its error: ")[1].split("\nAn answer that")[0]
    assert "forbidden" not in shown
    assert "It led to: Import statements are forbidden." in prompt


# What the loop may trust: a stored state, a test answer, a blame, a closed list, and the order of a
# whole-part answer. Each runs the real reducer; the stored ones also the real state codec and test effect.


_OLD_ROW = Path(__file__).with_name("stored_row_566ce584.json")


def _fold(payload: str, message: Any) -> tuple[Any, ModelGenerationRow | None]:
    """One dispatch as the runtime makes it: bind the row, handle, flush through the codec."""
    codec = StateIoCodec()
    key = json.loads(payload)["job_key"]
    token = CONTEXTVAR_STATE_IO_ROWS.set({key: (payload, 1)})
    try:
        reduced = HandlerFunctionGenerationReducer().handle(message)
        staged = codec.flush(key)
    finally:
        CONTEXTVAR_STATE_IO_ROWS.reset(token)
    return reduced, None if staged is None else codec.decode(staged)


def _old_message(kind: str, run: ModelGenerationState) -> Any:
    """Every way into a stored run: a test result, a model answer, a tick and the run command again."""
    calls = run.pending.items()
    if kind == "test_result":
        test = next(c.test_run for _, c in calls if c.test_run is not None)
        return _effect(test)
    if kind == "answer":
        key = next(k for k, c in calls if c.delegation is not None)
        return ModelGenerationAnswered(
            correlation_id=UUID(key),
            tenant_id="t",
            task_type="code_generation",
            model_used="recorded",
            endpoint_url="recorded",
            content=RIGHT["discounted"],
            quality_passed=True,
            quality_score=1.0,
            latency_ms=1,
            fallback_to_claude=False,
        )
    if kind == "tick":
        return ModelGenerationCheckDue(
            run_id=run.run_id, now=run.emitted_at + timedelta(seconds=10_000)
        )
    return ModelGenerationRunAdmitted(request=run_request(), limits=Run().limits)


def _effect(test_run: ModelTestRunRequest) -> Any:
    return HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=60)
    ).handle(test_run)


def _stamped(payload: str) -> str:
    """The stored row with every pending call already seen by a tick, so a later one expires it."""
    row = StateIoCodec().decode(payload)
    assert row.run is not None
    pending = {
        k: c.model_copy(update={"waiting_since": row.run.emitted_at})
        for k, c in row.run.pending.items()
    }
    run = row.run.model_copy(update={"pending": pending})
    return row.model_copy(update={"run": run}).model_dump_json()


@pytest.mark.parametrize("kind", ["test_result", "answer", "tick", "start"])
def test_one_task_per_function_unfit_stored_state_ends_once_under_the_older_rule(
    kind: str,
) -> None:
    payload = _stamped(_OLD_ROW.read_text(encoding="utf-8"))
    old = StateIoCodec().decode(payload).run
    assert old is not None
    assert getattr(old, "state_version", None) is None
    message = _old_message(kind, old)
    reduced, row = _fold(payload, message)
    assert row is not None
    assert row.run is not None
    (end,) = reduced.emissions
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "no version" in end.error
    assert all(call in end.error for call in old.pending)
    assert not reduced.open
    assert row.run.pending == old.pending
    again, unchanged = _fold(row.model_dump_json(), message)
    # A closed run sends nothing again; a tick only takes it off the list of open runs.
    assert again is None or not again.emissions
    assert unchanged is None


@pytest.mark.parametrize(
    ("field", "value", "said"),
    [
        ("state_version", None, "carries no version"),
        ("state_version", 1, "has version 1"),
        ("contract_hash", "0" * 64, "contract digest"),
        ("phase", None, "phase"),
        ("phase", "closed", "phase"),
    ],
)
def test_one_task_per_function_unfit_stored_state_ends_once_with_no_request(
    field: str, value: object, said: str
) -> None:
    run, tasks = start()
    assert run.state is not None
    assert (run.state.state_version, run.state.phase) == (2, "building")
    data = run.state.model_dump(mode="json") | {field: value}
    run.state = ModelGenerationState.model_validate(data)
    out = run.answer(tasks["line_total"], RIGHT["line_total"])
    (end,) = out.emissions
    assert end.outcome is EnumRunOutcome.REFUSED
    assert said in end.error
    closed = run.state
    again = run.answer(tasks["line_total"], RIGHT["line_total"])
    assert not again.emissions
    assert run.state == closed


@pytest.mark.parametrize(
    "changed", ["module_source", "joined_source", "test_source", "check_ids"]
)
def test_one_task_per_function_a_test_answer_of_another_source_is_not_consumed(
    changed: str,
) -> None:
    run, tasks = start()
    (sent,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    other = (
        tuple(reversed(sent.check_ids))
        if changed == "check_ids"
        else getattr(sent, changed) + "\n# another\n"
    )
    before = run.state
    for late in (
        _effect(sent.model_copy(update={changed: other})),
        _effect(sent).model_copy(update={"request_digest": ""}),
    ):
        out = run.feed(late)
        assert out.dropped
        assert not out.emissions
        assert run.state == before
    right = _effect(sent)
    assert run.feed(right).emissions
    assert run.feed(right).dropped


_NEGATIVE = "if amount < 0:\n    raise ValueError(amount)\n"


@pytest.mark.parametrize(
    ("data", "discounted"),
    [
        # An unrelated negative case of the same error class: the helper raises it for 200.
        ("refusing", _NEGATIVE + "if amount == 200:\n    raise ValueError(amount)\n"),
        # A right helper that refuses, by its declared error, a valid input no check holds.
        ("declared", _NEGATIVE + "if amount > 180:\n    raise ValueError(amount)\n"),
    ],
)
def test_repair_order_a_declared_error_on_an_unheld_input_is_nobodys(
    data: str, discounted: str
) -> None:
    contract_ = _refusing_data()
    if data == "declared":
        contract_["parts"][0]["functions"][1]["errors"] = ["ValueError"]
    run, tasks = start(data=contract_)
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], discounted + RIGHT["discounted"])
    out = judged(run, tasks["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    out = run.feed(run_tests(part))
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNASSIGNED


@pytest.mark.parametrize(
    "discounted",
    [
        "if amount == 200:\n    raise ValueError(amount)\n" + RIGHT["discounted"],
        "if amount == 200:\n    return str(amount)\n" + RIGHT["discounted"],
    ],
)
def test_repair_order_a_helper_that_breaks_its_own_contract_is_repaired(
    discounted: str,
) -> None:
    # No check of this helper expects the error, so raising it is a crash; a wrong type is its own.
    _run, out = _to_the_part({"discounted": discounted})
    assert _repaired(_run, out) == "discounted"


def _partly(run: Run, tasks: dict[str, ModelDelegationRequest]) -> Any:
    """discounted passes one of its two checks, then line_total goes in circles."""
    judged(run, tasks["cart_total"], RIGHT["cart_total"])
    judged(run, tasks["discounted"], "return 150")
    return _turns(run, tasks["line_total"], _A, _B, _A)


@pytest.mark.parametrize(
    "content",
    [
        "no code at all",
        _WHOLE.replace(RIGHT["line_total"], "return 0"),
        _WHOLE.split("def cart_total")[0] + "```",
    ],
)
def test_repair_order_a_rejected_whole_part_forgets_no_function(content: str) -> None:
    run, tasks = start(8)
    _partly(run, tasks)
    assert run.state is not None
    bodies = dict(run.state.bodies)
    (whole,) = _wholes(run)
    queue = run.tests(run.feed(answer(whole.correlation_id, content)))
    sent: dict[str, ModelDelegationRequest] = {}
    while queue:
        out = run.feed(run_tests(queue.pop(0)))
        queue.extend(run.tests(out))
        sent.update(run.tasks(out))
    assert run.state.whole_attempt == "rejected"
    assert run.state.bodies == bodies
    assert not run.ended()
    asked = {c.function for c in run.state.pending.values() if c.delegation is not None}
    assert asked == {"line_total", "discounted"}


def test_repair_order_a_rejected_level_verdict_restores_the_blame_with_the_body() -> (
    None
):
    run, out = _to_the_part({"cart_total": _CALLER_WRONG})
    assert run.state is not None
    kept = dict(run.state.gates["part:pricing"].blames)
    asked = run.feed(run_tests(run.tests(out)[0]))
    out = judged(run, run.tasks(asked)["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    result = verdict(part, ("part_ten", "part_two"))
    result = result.model_copy(
        update={
            "results": tuple(
                r
                if r.check_id == TYPE_CHECK
                else r.model_copy(update={"detail": '["helper","line_total",1,"",{}]'})
                for r in result.results
            )
        }
    )
    run.feed(result)
    kept_body = render.extract_body(_CALLER_WRONG, "cart_total")
    assert run.state.bodies["cart_total"] == kept_body
    assert run.state.gates["part:pricing"].blames == kept


@pytest.mark.parametrize("level", ["part", "workflow"])
def test_no_level_is_skipped_a_whole_answer_is_tested_bottom_up(level: str) -> None:
    run, tasks = start(8)
    _partly(run, tasks)
    (whole,) = _wholes(run)
    queue = run.tests(run.feed(answer(whole.correlation_id, _WHOLE)))
    functions = len(queue)
    seen: list[EnumGenerationLevel] = []
    while queue:
        test_run = queue.pop(0)
        seen.append(test_run.level)
        out = run.feed(run_tests(test_run))
        more = run.tests(out)
        if len(seen) < functions:
            assert not more, "no level above before every function passed"
        queue.extend(more)
    assert seen[:functions] == [EnumGenerationLevel.FUNCTION] * functions
    assert seen[functions] is EnumGenerationLevel.PART


def test_no_level_is_skipped_a_part_is_not_joined_with_a_function_not_ready() -> None:
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    out = judged(run, tasks["discounted"], "return 150")
    repair = run.tasks(out)["discounted"]
    out = judged(run, tasks["cart_total"], RIGHT["cart_total"])
    assert not run.tests(out)
    assert run.state is not None
    assert run.state.ready == {"line_total", "cart_total"}
    out = judged(run, repair, RIGHT["discounted"])
    (part,) = run.tests(out)
    assert part.level is EnumGenerationLevel.PART


def test_ready_before_first_call_names_the_checks_left_open_and_proves_what_can_run() -> (
    None
):
    run, tasks = start()
    assert run.state is not None
    assert "run_one" in run.state.open_obligations()
    _complete(run, tasks)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert end.unproven_checks == ()
    assert run.state.open_obligations() == ()


def test_ready_before_first_call_defers_no_check_that_can_run() -> None:
    run, _steps = _ran(_shelf_data())
    assert run.state is not None
    assert run.state.unproven_joined == ()
    assert {"level_one", "flow_one", "run_one"} <= run.state.refuted


@pytest.mark.parametrize("where", ["rule", "task"])
def test_ready_before_first_call_finds_a_closed_list_by_its_type(where: str) -> None:
    data = _shelf_data()
    if where == "task":
        data["task"] = "Audit a shelf and answer with a Kind."
    else:
        data = _shelf_data("Return one finding; its Kind is not asked.")
    run, _steps = _ran(data)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "Kind" in end.error
    assert not [e for e in run.sent if isinstance(e, ModelDelegationRequest)]


def test_ready_before_first_call_the_whole_part_question_names_what_is_refused() -> (
    None
):
    run, tasks = start(8)
    _partly(run, tasks)
    (whole,) = _wholes(run)
    for name in ("line_total", "discounted", "cart_total"):
        assert f"A body of {name} with one of these is refused" in whole.prompt
    assert "Import statements are forbidden." in whole.prompt


@dataclass(frozen=True)
class _Pair:
    count: object


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (_Pair(1), _Pair(True)),
        (_Pair((1,)), _Pair((1.0,))),
        ({1}, {True}),
        ({1: "a"}, {1: "a", 2: "b"}),
    ],
)
def test_record_types_a_nested_field_is_compared_by_its_type(
    left: object, right: object
) -> None:
    scope: dict[str, Any] = {}
    exec(render._SAME, scope)
    assert not scope["_same"](left, right)
    assert scope["_same"](left, left)


def test_no_level_is_skipped_the_join_itself_asks_that_every_function_is_ready() -> (
    None
):
    # Nothing is waited for and one function is not ready: only the join's own check holds the part back.
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    judged(run, tasks["discounted"], RIGHT["discounted"])
    (lone,) = run.tests(run.answer(tasks["cart_total"], RIGHT["cart_total"]))
    assert run.state is not None
    run.state = run.state.model_copy(update={"ready": frozenset({"line_total"})})
    out = confirmed(run, run.feed(run_tests(lone)))
    assert not [t for t in run.tests(out) if t.level is EnumGenerationLevel.PART]


# AC16: the closed grammar, the pinned frame and the strict type check.
def _one_check(
    check_id: str, function: str, arguments: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": check_id,
        "function": function,
        "requirements": [1],
        "arguments": [{"name": k, "value": v} for k, v in arguments.items()],
        "expected": expected,
        "source": "rule",
    }


_FORMS: dict[str, tuple[list[dict[str, Any]], str, dict[str, Any], Any, str]] = {
    "optional": (
        [{"name": "name", "type": "str | None"}],
        "str",
        {"name": _typed("str | None", None)},
        "nobody",
        "return name or 'nobody'",
    ),
    "set": (
        [{"name": "tags", "type": "frozenset[str]"}],
        "int",
        {"tags": _typed("frozenset[str]", ["b", "a"])},
        2,
        "return len(tags)",
    ),
    "time": (
        [{"name": "at", "type": "datetime"}],
        "int",
        {"at": _typed("datetime", "2026-03-01T00:00:00+00:00")},
        2026,
        "return at.year",
    ),
    "keyword_only": (
        [
            {"name": "a", "type": "int"},
            {"name": "b", "type": "int", "keyword_only": True},
        ],
        "int",
        {"a": _typed("int", 1), "b": _typed("int", 2)},
        3,
        "return a + b",
    ),
}
_WRONG_OF = {"str": "return 'x'", "int": "return -1"}


def _forms_data(*forms: str) -> dict[str, Any]:
    functions, checks = [], []
    for form in forms:
        parameters, result, arguments, expected, _ = _FORMS[form]
        done = _one_check(
            f"own_{form}", f"f_{form}", arguments, _typed(result, expected)
        )
        checks.append(done)
        functions.append(
            {
                "name": f"f_{form}",
                "parameters": parameters,
                "result": result,
                "requirements": [{"number": 1, "text": f"The {form} rule."}],
                "done": [done],
                "wrong_body": _WRONG_OF[result],
            }
        )

    def level(prefix: str) -> dict[str, Any]:
        return {
            "requirements": [{"number": 1, "text": "Every rule holds."}],
            "done": [{**c, "id": f"{prefix}_{c['id']}"} for c in checks],
        }

    return {
        "task": "State each form.",
        "parts": [{"name": "forms", "functions": functions, "level": level("part")}],
        "workflow": level("flow"),
        "runtime": level("run"),
    }


def _real_run(
    data: Any,
    bodies: dict[str, list[str]],
    request: Any = None,
    in_process: bool = False,
) -> tuple[ModelGenerationEnded, list[ModelDelegationRequest]]:
    """The real reducer and test effect; the answers of each function are scripted in order.

    ``in_process`` runs the tests in this process, for a type only the test package holds.
    """
    runner = HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=90)
    )
    reducer = HandlerFunctionGenerationReducer()
    out = reducer.handle(
        ModelGenerationReduceInput(
            state=None,
            message=request or request_for(data),
            limits=_limits_for_run(),
        )
    )
    queue = list(out.emissions)
    asked: list[ModelDelegationRequest] = []
    ended: list[ModelGenerationEnded] = []
    left = {name: list(answers) for name, answers in bodies.items()}
    while queue:
        sent = queue.pop(0)
        if isinstance(sent, ModelGenerationEnded):
            ended.append(sent)
            continue
        if isinstance(sent, ModelTestRunRequest):
            message: Any = run_tests(sent) if in_process else runner.handle(sent)
        elif isinstance(sent, ModelDelegationRequest):
            asked.append(sent)
            (name,) = [
                n for n in left if f"Write the whole function `def {n}(" in sent.prompt
            ]
            answers = left[name]
            message = answer(
                sent.correlation_id, answers.pop(0) if len(answers) > 1 else answers[0]
            )
        else:
            continue
        out = reducer.handle(
            ModelGenerationReduceInput(state=out.state, message=message)
        )
        queue.extend(out.emissions)
    (end,) = ended
    return end, asked


def test_types_are_stated_and_checked_in_every_form_to_tests_passed() -> None:
    data = _forms_data(*_FORMS)
    end, asked = _real_run(data, {f"f_{k}": [v[4]] for k, v in _FORMS.items()})
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    prompt = asked[0].prompt
    for signature in (
        "def f_optional(name: str | None) -> str:",
        "def f_set(tags: frozenset[str]) -> int:",
        "def f_time(at: datetime) -> int:",
        "def f_keyword_only(a: int, *, b: int) -> int:",
    ):
        assert signature in prompt


_RED = "bad: str = 0\nreturn "


def test_types_are_stated_and_checked_so_a_red_body_never_passes_the_run() -> None:
    bodies = {name: [body] for name, body in RIGHT.items()}
    for name in ("line_total", "discounted"):
        bodies[name] = [RIGHT[name].replace("return ", _RED, 1)]
    end, _ = _real_run(contract_data(), bodies)
    assert end.outcome is EnumRunOutcome.STUCK, end.error
    assert end.test == TYPE_CHECK


def test_types_are_stated_and_checked_a_red_body_is_repaired_with_the_error() -> None:
    bodies = {name: [body] for name, body in RIGHT.items()}
    bodies["line_total"] = [
        RIGHT["line_total"].replace("return ", _RED, 1),
        RIGHT["line_total"],
    ]
    end, asked = _real_run(contract_data(), bodies)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    assert "bad: str" not in end.module_source
    (again,) = [t for t in asked if "Its error: artifact.py" in t.prompt]
    assert "def line_total(" in again.prompt.rsplit("Write the whole", 1)[1]
    # The siblings are kept: each was asked once.
    assert len(asked) == len(RIGHT) + 1


def test_types_are_stated_and_checked_a_red_frame_asks_no_model() -> None:
    data = _forms_data("optional")
    frame = frame_of(data) + "\n\nwrong: int = 'no'\n"
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    end, asked = _real_run(data, {"f_optional": ["return ''"]}, request)
    assert (end.outcome, end.item, asked) == (EnumRunOutcome.REFUSED, "frame", [])
    assert "Incompatible types" in end.error


@pytest.mark.parametrize(
    ("frame_edit", "said"),
    [
        (("str | None", "str"), "differs"),
        (("name: str | None", "name: str | None = None"), "differs"),
        (("name: str | None", "*, name: str | None"), "differs"),
        (("name: str | None", "name: str | None, *rest: str"), "differs"),
        (("def f_optional", "async def f_optional"), "cannot state"),
        (("def f_optional", "def other"), "0 times"),
        ((") -> str:", ") -> int:"), "differs"),
    ],
)
def test_types_are_stated_and_checked_against_the_pinned_frame(
    frame_edit: tuple[str, str], said: str
) -> None:
    data = _forms_data("optional")
    frame = frame_of(data).replace(*frame_edit)
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    (end,) = Run().feed(request).emissions
    assert isinstance(end, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert said in end.error


def test_types_are_stated_and_checked_keyword_only_passed_by_position_is_refused() -> (
    None
):
    data = _forms_data("keyword_only")
    frame = frame_of(data).replace("*, b: int", "b: int")
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    (end,) = Run().feed(request).emissions
    assert isinstance(end, ModelGenerationEnded)
    assert "differs" in end.error


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"frame_source": "x = 1\n"}, "not the frame the contract pins"),
        ({"contract": None}, "pins no frame"),
    ],
)
def test_types_are_stated_and_checked_only_with_the_frame_the_contract_pins(
    change: dict[str, Any], said: str
) -> None:
    request = run_request()
    if "contract" in change:
        change = {"contract": ModelGenerationContract.model_validate(contract_data())}
    (end,) = Run().feed(request.model_copy(update=change)).emissions
    assert isinstance(end, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert said in end.error


@pytest.mark.parametrize(
    "form",
    [
        "int | str",
        "str | int | None",
        "Optional[str]",
        "dict[str, int]",
        "set[int]",
        "frozenset[list[int]]",
        "list[float]",
        "tuple[int, str]",
    ],
)
def test_types_are_stated_and_checked_or_the_form_is_named(form: str) -> None:
    data = _forms_data("optional")
    data["parts"][0]["functions"][0]["parameters"][0]["type"] = form
    with pytest.raises(ValidationError, match="cannot be stated"):
        ModelGenerationContract.model_validate(data)


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("frozenset[str]", ["a", "a"]),
        ("int", True),
        ("tuple[int, ...]", [1, True]),
        ("datetime", "2026-03-01T00:00:00"),
        ("str", None),
    ],
)
def test_types_are_stated_and_checked_in_each_value(kind: str, value: Any) -> None:
    with pytest.raises(ValidationError, match="is not of type"):
        ModelTypedValue(type=kind, value=value)


def test_types_are_stated_and_checked_null_is_a_value_and_sets_have_one_order() -> None:
    assert ModelTypedValue(type="str | None", value=None).literal() == "None"
    one = ModelTypedValue(type="frozenset[str]", value=["b", "a"])
    other = ModelTypedValue(type="frozenset[str]", value=["a", "b"])
    assert (one.canonical(), one.literal()) == (other.canonical(), other.literal())
    ordered = ModelTypedValue(type="tuple[str, ...]", value=["b", "a"])
    assert ordered.literal() == "('b', 'a', )"


@pytest.mark.parametrize("fault", ["missing", "twice", "other_sources", "other_tool"])
def test_types_are_stated_and_checked_or_the_verdict_is_not_judged(
    fault: str,
) -> None:
    run, tasks = start()
    (test_run,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    assert test_run.check_ids.count(TYPE_CHECK) == 1
    done = run_tests(test_run)
    types = done.results[-1]
    identity = ModelTypeIdentity.model_validate_json(types.detail)
    if fault == "missing":
        results = done.results[:-1]
    elif fault == "twice":
        results = (*done.results, types)
    else:
        change = {"sources": "0"} if fault == "other_sources" else {"tool": "mypy 0"}
        detail = identity.model_copy(update=change).model_dump_json()
        results = (*done.results[:-1], types.model_copy(update={"detail": detail}))
    out = run.feed(done.model_copy(update={"results": results}))
    assert run.state is not None
    assert "line_total" not in run.state.bodies
    (said,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert said.unserved


def test_types_are_stated_and_checked_against_typed_stubs_of_the_other_functions() -> (
    None
):
    run, tasks = start()
    judged(run, tasks["line_total"], RIGHT["line_total"])
    (test_run,) = run.tests(run.answer(tasks["discounted"], RIGHT["discounted"]))
    (source,) = test_run.type_sources
    assert RIGHT["discounted"] in source
    assert RIGHT["line_total"] not in source
    assert "def line_total(price: int, quantity: int) -> int:" in source


def test_types_are_stated_and_checked_a_red_level_is_charged_to_nobody() -> None:
    run, tasks = start()
    for name in ("line_total", "discounted", "cart_total"):
        sent = judged(run, tasks[name], RIGHT[name])
    (part,) = run.tests(sent)
    assert part.type_sources
    run.feed(verdict(part, (TYPE_CHECK,)))
    (end,) = run.ended()
    assert (end.outcome, end.test, end.function) == (
        EnumRunOutcome.UNASSIGNED,
        TYPE_CHECK,
        "",
    )


# One type per name, one key per call, the stored version first, and what a verdict and a body may hold,
# each through the reducer, renderer or test effect.

_FIXTURES = "tests.nodes.node_function_generation_reducer.generation_fixtures"


@pytest.mark.parametrize(
    "line",
    [
        f"from {_FIXTURES} import Shelf as Item, Kind, Priced",
        "from omnimarket.models.function_generation import ModelCheckResult as Item"
        f"\nfrom {_FIXTURES} import Kind, Priced",
        f"from {_FIXTURES} import Kind, Priced\n\n\nclass Item:\n    pass",
        f"from {_FIXTURES} import Item, Kind, Priced\nfrom {_FIXTURES} import Shelf as Item",
        f"from {_FIXTURES} import Item, Kind, Priced\nItem = dict",
    ],
)
def test_types_are_stated_and_checked_so_one_name_is_one_type_in_the_frame(
    line: str,
) -> None:
    data = _record_data()
    frame = frame_of(data).replace(data["imports"][0], line)
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    out = Run().feed(request)
    assert not [e for e in out.emissions if isinstance(e, ModelTestRunRequest)]
    (end,) = out.emissions
    assert isinstance(end, ModelGenerationEnded)
    assert (end.outcome, end.item) == (EnumRunOutcome.REFUSED, "priced")
    assert "Item" in end.error


def test_types_are_stated_and_checked_so_two_symbols_never_share_a_name() -> None:
    data = _record_data()
    # A name no signature states: a body could still read it.
    data["imports"] += [
        f"from {_FIXTURES} import Shelf as Held",
        f"from {_FIXTURES} import Bag as Held",
    ]
    frame = frame_of(data)
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    (end,) = Run().feed(request).emissions
    assert isinstance(end, ModelGenerationEnded)
    assert "Held to two different symbols" in end.error


def test_types_are_stated_and_checked_with_the_revision_of_each_imported_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = tmp_path / "revised_types_omn28423.py"
    module.write_text("class Item:\n    pass\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    run = ModelTestRunRequest(
        correlation_id=uuid4(),
        run_id=uuid4(),
        contract_hash="h",
        level=EnumGenerationLevel.FUNCTION,
        item="x",
        module_source="",
        test_source="",
        check_ids=(TYPE_CHECK,),
        type_sources=("from revised_types_omn28423 import Item\n",),
    )

    def identity() -> str:
        (result,) = _effect(run).results
        return result.detail

    first = identity()
    assert identity() == first
    module.write_text("class Item:\n    price: int\n", encoding="utf-8")
    assert identity() != first


def test_types_are_stated_and_checked_and_a_changed_module_judges_nothing() -> None:
    run, tasks = start()
    (sent,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    done = run_tests(sent)
    results = []
    for result in done.results:
        if result.check_id == TYPE_CHECK:
            identity = ModelTypeIdentity.model_validate_json(result.detail)
            changed = identity.model_copy(update={"modules": "other"})
            result = result.model_copy(update={"detail": changed.model_dump_json()})
        results.append(result)
    out = run.feed(done.model_copy(update={"results": tuple(results)}))
    (said,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert "changed" in said.unserved
    assert run.state is not None
    assert "line_total" not in run.state.bodies


_IGNORED = "#" + " type: ignore"


@pytest.mark.parametrize(
    "answered",
    [
        f"bad: str = 0  {_IGNORED}\nreturn price * quantity",
        f"```python\nbad: str = 0  {_IGNORED}\nreturn price * quantity\n```",
        "def line_total(price: int, quantity: int) -> int:\n"
        f"    bad: str = 0  {_IGNORED}\n    return price * quantity",
    ],
)
def test_types_are_stated_and_checked_and_no_comment_of_a_model_is_kept(
    answered: str,
) -> None:
    bodies = {name: [body] for name, body in RIGHT.items()}
    bodies["line_total"] = [answered, RIGHT["line_total"]]
    end, asked = _real_run(contract_data(), bodies)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    assert "ignore" not in end.module_source
    assert len(asked) == len(RIGHT) + 1


def _keyed_data(kind: str) -> dict[str, Any]:
    """A caller and the helper it calls with a tuple, or a record holding a set, beside a set type."""
    parameter, value, total = {
        "tuple": ("tuple[int, ...]", [1, 2], 3),
        "record": ("Bag", {"items": [8, 0]}, 8),
    }[kind]
    arguments = {"given": _typed(parameter, value)}
    inner = _one_check("own_inner", "inner", arguments, _typed("int", total))
    outer = _one_check("own_outer", "outer", arguments, _typed("int", total))
    outer["calls"] = [
        {
            "function": "inner",
            "arguments": [{"name": "given", "value": arguments["given"]}],
        }
    ]
    data = _forms_data("set")
    part = data["parts"][0]
    for name, check, calls in (("inner", inner, []), ("outer", outer, ["inner"])):
        part["functions"].append(
            {
                "name": name,
                "parameters": [{"name": "given", "type": parameter}],
                "result": "int",
                "calls": calls,
                "requirements": [{"number": 1, "text": "Add the numbers."}],
                "done": [check],
                "wrong_body": "return -1",
            }
        )
    if kind == "record":
        data["imports"] = [f"from {_FIXTURES} import Bag"]
    return data


@pytest.mark.parametrize(
    ("kind", "inner", "outer"),
    [
        ("tuple", "return sum(given)", "return inner(given)"),
        (
            "record",
            "return sum(given.items)",
            "return inner(Bag(items=frozenset([0, 8])))",
        ),
    ],
)
def test_stated_calls_have_one_key_however_a_set_is_spelled(
    kind: str, inner: str, outer: str
) -> None:
    bodies = {"f_set": [_FORMS["set"][4]], "inner": [inner], "outer": [outer]}
    end, asked = _real_run(_keyed_data(kind), bodies, in_process=kind == "record")
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    assert len(asked) == 3


def test_ready_before_first_call_refuses_the_id_of_the_type_check() -> None:
    data = _cart_data()
    data["workflow"]["done"][0]["id"] = TYPE_CHECK
    with pytest.raises(ValidationError, match=TYPE_CHECK):
        ModelGenerationContract.model_validate(data)


def test_one_task_per_function_a_result_reported_twice_advances_nothing() -> None:
    run, tasks = start()
    (sent,) = run.tests(run.answer(tasks["line_total"], RIGHT["line_total"]))
    done = run_tests(sent)
    doubled = done.model_copy(update={"results": (done.results[0], *done.results)})
    out = run.feed(doubled)
    (said,) = [e for e in out.emissions if isinstance(e, ModelGenerationVerdict)]
    assert said.unserved
    assert run.state is not None
    assert "line_total" not in run.state.bodies


def test_only_its_own_failure_proves_every_runtime_check_on_the_real_assembly() -> None:
    run, tasks = start()
    _complete(run, tasks)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert end.unproven_checks == ()
    assert run.state is not None
    assert "run_one" in run.state.proven


@pytest.mark.parametrize("function", ["receipt", "line_total"])
def test_only_its_own_failure_proves_no_run_passes_over_a_runtime_check_that_fails(
    function: str,
) -> None:
    data = _cart_data()
    check = data["runtime"]["done"][0]
    if function == "line_total":
        check.update(
            function="line_total",
            arguments=[
                {"name": "price", "value": _typed("int", 2)},
                {"name": "quantity", "value": _typed("int", 2)},
            ],
            expected=_typed("int", 999),
        )
    else:
        check["expected"] = _typed("str", "total 999")
    end, _ = _real_run(data, {name: [body] for name, body in RIGHT.items()})
    assert end.outcome is not EnumRunOutcome.TESTS_PASSED


def _row(state: ModelGenerationState) -> dict[str, Any]:
    row = ModelGenerationRow(job_key="0" * 23 + "8", state="OPEN", run=state)
    return row.model_dump(mode="json")


def _unreadable(payload: dict[str, Any], fault: str) -> str:
    run = payload["run"]
    if fault == "phase":
        run["phase"] = "frozen"
    elif fault == "later_field":
        run |= {"state_version": 3, "lease": "x"}
    elif fault == "row_field":
        payload["lease"] = "x"
    else:
        run["state_version"] = 1
        run["contract"]["parts"][0]["functions"][0]["result"] = "dict[str, int]"
    return json.dumps(payload)


@pytest.mark.parametrize("kind", ["test_result", "answer", "tick", "start"])
@pytest.mark.parametrize(
    ("fault", "said"),
    [
        ("phase", "'frozen' is not known"),
        ("later_field", "has version 3"),
        ("row_field", "cannot be read"),
        ("older_value", "has version 1"),
    ],
)
def test_one_task_per_function_unfit_stored_state_ends_once_though_unreadable(
    kind: str, fault: str, said: str
) -> None:
    run, tasks = start()
    run.answer(tasks["line_total"], RIGHT["line_total"])
    assert run.state is not None
    message = _old_message(kind, run.state)
    row = _row(run.state)
    row["job_key"] = run.state.run_id.hex[:24]
    reduced, staged = _fold(_unreadable(row, fault), message)
    (end,) = reduced.emissions
    assert end.outcome is EnumRunOutcome.REFUSED
    assert said in end.error
    assert all(call in end.error for call in run.state.pending)
    assert end.run_id == run.state.run_id
    assert not reduced.open
    assert staged is not None
    assert staged.state == "COMPLETED"
    again, unchanged = _fold(staged.model_dump_json(), message)
    assert again is None or not again.emissions
    assert unchanged is None


def test_one_task_per_function_unfit_stored_state_ends_once_and_a_closed_row_stays_closed() -> (
    None
):
    run, _tasks = start()
    assert run.state is not None
    closed = run.state.model_copy(
        update={"outcome": EnumRunOutcome.STUCK, "pending": {}}
    )
    row = _row(closed) | {"job_key": closed.run_id.hex[:24], "state": "COMPLETED"}
    reduced, staged = _fold(
        _unreadable(row, "later_field"), _old_message("start", closed)
    )
    assert reduced is None
    assert staged is None


def test_repair_order_a_whole_answer_that_fails_joined_changes_no_stored_body() -> None:
    run, tasks = start(8)
    _partly(run, tasks)
    assert run.state is not None
    before = dict(run.state.bodies)
    (whole,) = _wholes(run)
    queue = run.tests(run.feed(answer(whole.correlation_id, _WHOLE)))
    while queue:
        test_run = queue.pop(0)
        if test_run.level is EnumGenerationLevel.PART:
            run.feed(verdict(test_run, ("part_ten",)))
            break
        queue.extend(run.tests(run.feed(run_tests(test_run))))
    assert run.state.whole_attempt == "rejected"
    assert run.state.bodies == before


def test_no_level_is_skipped_a_lower_test_that_passes_asks_the_model_nothing() -> None:
    run, out = _to_the_part({"line_total": _HELPER_NO_INT})
    assert run.state is not None
    bodies = dict(run.state.bodies)
    asked_before = len([e for e in run.sent if isinstance(e, ModelDelegationRequest)])
    while not run.ended():
        (baseline,) = run.tests(out)
        out = run.feed(verdict(baseline))
        assert not run.tasks(out)
    assert len([e for e in run.sent if isinstance(e, ModelDelegationRequest)]) == (
        asked_before
    )
    assert run.state.bodies == bodies


def test_no_level_is_skipped_an_unattributed_failure_changes_no_item() -> None:
    run, out = _to_the_part({"line_total": _HELPER_SILENT})
    assert run.state is not None
    assert set(run.state.bodies) == {"line_total", "discounted", "cart_total"}
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert (end.outcome, end.level, end.test) == (
        EnumRunOutcome.UNASSIGNED,
        EnumGenerationLevel.PART,
        "part_ten",
    )
    assert run.state.bodies["line_total"] == _HELPER_SILENT


def _add_two_data() -> dict[str, Any]:
    """One function that calls nothing, checked at another input on each level."""

    def level(name: str, value: int) -> dict[str, Any]:
        check = _one_check(
            name, "add_two", {"a": _typed("int", value)}, _typed("int", value + 2)
        )
        return {"requirements": [{"number": 1, "text": "Add two."}], "done": [check]}

    function = {
        "name": "add_two",
        "parameters": [{"name": "a", "type": "int"}],
        "result": "int",
        "wrong_body": "return a",
        **level("at_three", 3),
    }
    part = {"name": "adding", "functions": [function], "level": level("at_seven", 7)}
    return {
        "task": "Add two.",
        "parts": [part],
        "workflow": level("at_eleven", 11),
        "runtime": level("at_nineteen", 19),
    }


@pytest.mark.parametrize(
    ("body", "passes"),
    [("return a + 2", True), ("return a + 1 if a == 19 else a + 2", False)],
)
def test_only_its_own_failure_proves_and_each_runtime_check_needs_its_own_pass(
    body: str, passes: bool
) -> None:
    end, _ = _real_run(_add_two_data(), {"add_two": [body]})
    assert (end.outcome is EnumRunOutcome.TESTS_PASSED) == passes, end.error
    if not passes:
        assert end.test == "at_nineteen"


def test_only_its_own_failure_proves_and_no_id_passes_under_another() -> None:
    run, tasks = start()
    queue = list(tasks.items())
    while queue:
        name, task = queue.pop(0)
        pending = run.tests(run.answer(task, RIGHT[name]))
        while pending:
            test_run = pending.pop(0)
            if test_run.level is EnumGenerationLevel.WORKFLOW:
                done = run_tests(test_run)
                (flow,) = [r for r in done.results if r.check_id == "flow_one"]
                swapped = tuple(
                    flow if r.check_id == "run_one" else r for r in done.results
                )
                out = run.feed(done.model_copy(update={"results": swapped}))
                (said,) = [
                    e for e in out.emissions if isinstance(e, ModelGenerationVerdict)
                ]
                assert said.unserved
                assert not run.ended()
                return
            out = run.feed(run_tests(test_run))
            pending.extend(run.tests(out))
            queue.extend(run.tasks(out).items())
    raise AssertionError("the workflow was not tested")


@pytest.mark.parametrize(
    ("body", "refutes"),
    [
        ('raise ValueError("[check at_three]")', False),
        ('raise AssertionError("[check at_three]")', False),
        ('raise ValueError("no mark")', False),
        ('raise ValueError("[check at_seven]")', False),
        ('assert False, "[check at_three]"', False),
        ("return a", True),
    ],
)
def test_only_its_own_failure_proves_and_not_by_the_words_a_body_raises(
    body: str, refutes: bool
) -> None:
    data = _add_two_data()
    data["parts"][0]["functions"][0]["wrong_body"] = body
    end, asked = _real_run(data, {"add_two": ["return a + 2"]})
    assert (end.outcome is EnumRunOutcome.TESTS_PASSED) == refutes, end.error
    if not refutes:
        assert (end.outcome, end.test, asked) == (
            EnumRunOutcome.REFUSED,
            "at_three",
            [],
        )


def test_only_its_own_failure_proves_by_a_later_wrong_version() -> None:
    data = _add_two_data()
    function = data["parts"][0]["functions"][0]
    function["wrong_body"] = 'raise ValueError("[check at_three]")'
    function["more_wrong_bodies"] = ["return a"]
    end, _ = _real_run(data, {"add_two": ["return a + 2"]})
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error


# The reducer through its stored rows: what one delivery stages is what the next one reads.


class _Rows:
    def __init__(self) -> None:
        self.payloads: dict[str, str] = {}
        self.staged: list[ModelGenerationRow] = []

    def deliver(self, message: Any) -> Any:
        codec, key = StateIoCodec(), message.job_key
        bound = {key: (self.payloads[key], 1)} if key in self.payloads else {}
        token = CONTEXTVAR_STATE_IO_ROWS.set(bound)
        try:
            reduced = HandlerFunctionGenerationReducer().handle(message)
            staged = codec.flush(key)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(token)
        if staged is not None:
            self.payloads[key] = staged
            self.staged.append(codec.decode(staged))
        return reduced


def _admitted(request: Any, readable: bool) -> Any:
    """The run command as the orchestrator admits it, with the settings store up or down."""
    limits = _limits_for_run() if readable else None
    (admitted,) = HandlerFunctionGenerationOrchestrator(limits=lambda: limits).handle(
        request
    )
    return admitted


def test_stuck_is_named_an_unread_limit_is_kept_and_a_replay_starts_nothing() -> None:
    rows, request = _Rows(), run_request()
    told = rows.deliver(_admitted(request, readable=False))
    (end,) = told.emissions
    assert (end.outcome, end.run_id) == (EnumRunOutcome.REFUSED, request.correlation_id)
    # The refusal is stored by the very delivery that tells it, under the run id.
    (row,) = rows.staged
    assert row.job_key == job_key_of(request.correlation_id)
    assert (row.state, row.run) == ("COMPLETED", None)
    for readable in (True, False, True):
        again = rows.deliver(_admitted(request, readable=readable))
        assert (again.emissions, again.open) == ((end,), False)
    assert len(rows.staged) == 1
    fresh = request.model_copy(update={"correlation_id": UUID(int=7)})
    started = rows.deliver(_admitted(fresh, readable=True))
    assert started.open
    assert [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]


def test_stuck_is_named_a_kept_refusal_leaves_the_list_of_open_runs_alone() -> None:
    rows, request = _Rows(), run_request()
    rows.deliver(_admitted(request, readable=False))
    due = ModelGenerationCheckDue(run_id=request.correlation_id, now=AT)
    checked = rows.deliver(due)
    assert (checked.open, checked.emissions) == (False, ())
    assert len(rows.staged) == 1


def test_stuck_is_named_and_a_row_stored_before_refusals_still_loads() -> None:
    stored = Path(__file__).with_name("stored_row_566ce584.json").read_text()
    assert "refused" not in json.loads(stored)
    assert StateIoCodec().decode(stored).refused is None


@pytest.mark.parametrize("failed", [(0,), (1,), (2,), (0, 1, 2)])
def test_stuck_is_named_one_run_out_call_ends_the_run_and_sends_nothing(
    failed: tuple[int, ...],
) -> None:
    rows, request = _Rows(), run_request()
    first = rows.deliver(_admitted(request, readable=True))
    proofs_out = [e for e in first.emissions if isinstance(e, ModelTestRunRequest)]
    assert len(proofs_out) == 4
    for proof in proofs_out:
        told = rows.deliver(run_tests(proof))
    # Model calls: only these end a run by their number, a silent test never does.
    sent = [e for e in told.emissions if isinstance(e, ModelDelegationRequest)]
    assert len(sent) == 3
    for slot in failed:
        empty = answer(sent[slot].correlation_id, "").model_dump()
        rows.deliver(ModelGenerationAnswered.model_validate(empty))
    before = rows.staged[-1].run
    assert before is not None
    run_out = {k: c for k, c in before.pending.items() if c.unserved_calls}
    others = set(before.pending)
    for seconds in (0, 60):
        now = request.emitted_at + timedelta(seconds=seconds)
        out = rows.deliver(
            ModelGenerationCheckDue(run_id=request.correlation_id, now=now)
        )
    (end,) = [e for e in out.emissions if isinstance(e, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.UNSERVED
    assert not [
        e
        for e in out.emissions
        if isinstance(e, ModelTestRunRequest | ModelDelegationRequest)
    ]
    named = min(run_out)
    assert end.function == run_out[named].function
    listed = end.error.split("; calls cancelled: ")[1]
    assert {key for key in others if key in listed} == others - {named}


def test_stuck_is_named_a_failed_answer_that_ends_the_run_lists_the_others() -> None:
    run, tasks = start()
    out = run.feed(_failed(tasks["line_total"]))
    again = run.tasks(out)["line_total"]
    assert run.state is not None
    others = set(run.state.pending) - {str(again.correlation_id)}
    run.feed(_failed(again))
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNSERVED
    listed = end.error.split("; calls cancelled: ")[1]
    assert others
    assert all(key in listed for key in others)


def _failed(task: ModelDelegationRequest) -> ModelDelegationResult:
    return answer(task.correlation_id, "").model_copy(
        update={"failure_reason": "the model server is away"}
    )


@pytest.mark.parametrize(
    "frame_edit",
    [
        ("def f_set(", "def f_set[str]("),
        ("def f_set(", "def f_set[T]("),
        ("def f_set(", "@staticmethod\ndef f_set("),
        ("def f_set(", "async def f_set("),
        ("", "str = int\n"),
        ("", "type str = int\n"),
        ("", "class str:\n    pass\n\n\n"),
        ("", "from builtins import int as str\n"),
        ("", "from os.path import *\n"),
        ("NotImplementedError\n", "NotImplementedError\n\n\nf_set = repr\n"),
    ],
)
def test_types_are_stated_and_checked_or_the_frame_form_is_refused_first(
    frame_edit: tuple[str, str],
) -> None:
    data = _forms_data("set")
    old, new = frame_edit
    frame = frame_of(data).replace(old, new, 1) if old else new + frame_of(data)
    assert frame != frame_of(data)
    request = request_for(data).model_copy(
        update={"contract": pinned(data, frame), "frame_source": frame}
    )
    out = _Rows().deliver(_admitted(request, readable=True))
    (end,) = out.emissions
    assert isinstance(end, ModelGenerationEnded)
    assert (end.outcome, end.function) == (EnumRunOutcome.REFUSED, "f_set")
    assert "f_set" in end.error


def test_types_are_stated_and_checked_a_part_check_that_timed_out_is_nobodys() -> None:
    run, tasks = start()
    for name in ("line_total", "discounted", "cart_total"):
        sent = judged(run, tasks[name], RIGHT[name])
    (part,) = run.tests(sent)
    done = verdict(part, tuple(c for c in part.check_ids if c != TYPE_CHECK))
    late = tuple(
        r if r.passed else r.model_copy(update={"failure": EnumCheckFailure.TIMEOUT})
        for r in done.results
    )
    out = run.feed(done.model_copy(update={"results": late}))
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.UNASSIGNED


def test_only_unambiguous_missing_names_qualify_for_import_repair() -> None:
    from omnimarket.models.function_generation import ModelCheckResult

    permitted = {"Status": ("parts.status",), "Entry": ("parts.record",)}
    names = set(permitted)
    missing = ModelCheckResult(
        check_id="one",
        passed=False,
        failure=EnumCheckFailure.ERROR,
        error="NameError: name 'Status' is not defined\nmodule.py:7: NameError",
    )
    typing = ModelCheckResult(
        check_id=TYPE_CHECK,
        passed=False,
        error='artifact.py:8: error: Name "Entry" is not defined  [name-defined]',
    )
    decide = reducer_module.missing_type_imports
    assert decide((missing, typing, missing), permitted, names, False) == (
        "from parts.record import Entry",
        "from parts.status import Status",
    )
    assert not decide((missing,), permitted, names, True)
    assert not decide((missing,), permitted, {"Entry"}, False)
    assert not decide((missing,), {"Status": ("a", "b")}, names, False)
    other = typing.model_copy(
        update={"error": typing.error + "\nartifact.py:8: error: wrong type"}
    )
    assert not decide((missing, other), permitted, names, False)
    wrong = missing.model_copy(update={"failure": EnumCheckFailure.ASSERTION})
    assert not decide((typing, wrong), permitted, names, False)


def test_token_budget_stops_a_whole_part_retry_at_equality() -> None:
    run = Run()
    request = run_request().model_copy(update={"token_budget": 1})
    tasks = run.tasks(proofs(run, run.feed(request)))
    for name in ("discounted", "cart_total"):
        judged(run, tasks[name], RIGHT[name])
    out = _turns(run, tasks["line_total"], _A, _B)
    call = run.tasks(out)["line_total"]
    charged = answer(call.correlation_id, _A).model_copy(
        update={"prompt_tokens": 1, "total_tokens": 1}
    )
    (test,) = run.tests(run.feed(charged))
    last = run.feed(run_tests(test))
    assert not run.tasks(last)
    assert not _wholes(run)
    (ended,) = run.ended()
    assert ended.outcome is EnumRunOutcome.UNFINISHED
    assert ended.whole_attempt == "not_used"
    assert ended.total_tokens_in == 1


def test_refused_continuation_still_names_the_pass_and_budget() -> None:
    run = Run(max_tries=None)
    earlier = UUID(int=7)
    request = run_request().model_copy(
        update={"continues_run_id": earlier, "token_budget": 0}
    )
    out = run.feed(request)
    assert not run.tasks(out)
    assert not run.tests(out)
    (end,) = run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert (end.continues_run_id, end.token_budget) == (earlier, 0)
