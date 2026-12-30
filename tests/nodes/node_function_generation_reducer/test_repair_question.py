# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a repair question names, what is stored before it is sent, and how often it is sent (OMN-28619)."""

from __future__ import annotations

from typing import Any

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumCheckFailure,
    ModelGenerationRow,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    handler_function_generation_reducer as reducer,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    HandlerFunctionGenerationTest,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    contract,
    contract_data,
    run_tests,
)
from tests.nodes.node_function_generation_reducer.test_function_loop import (
    Run,
    judged,
    start,
)

_FIRST = "Return price times quantity."
_SECOND = "Never round."


def _two_rules() -> dict[str, Any]:
    data: dict[str, Any] = contract_data()
    line_total = data["parts"][0]["functions"][0]
    line_total["requirements"] = [
        {"number": 1, "text": _FIRST},
        {"number": 2, "text": _SECOND},
    ]
    for check in line_total["done"]:
        check["requirements"] = [2, 1, 2]
    return data


def _repairs(
    run: Run, function: str, bodies: list[str]
) -> list[ModelDelegationRequest]:
    """Answer the function's questions with ``bodies`` in turn, until the run asks no more."""
    task = _FIRST_TASKS[id(run)][function]
    asked: list[ModelDelegationRequest] = []
    for turn in range(40):
        out = judged(run, task, bodies[turn % len(bodies)])
        following = run.tasks(out)
        if function not in following:
            return asked
        task = following[function]
        asked.append(task)
    raise AssertionError("the loop never stopped asking")


_FIRST_TASKS: dict[int, dict[str, ModelDelegationRequest]] = {}


def _started(
    max_tries: int = 40, data: dict[str, Any] | None = None
) -> tuple[Run, dict[str, ModelDelegationRequest]]:
    run, tasks = start(max_tries, data=data)
    _FIRST_TASKS[id(run)] = tasks
    return run, tasks


def _evidence(prompt: str) -> str:
    """The question without its rejected answers."""
    return prompt.split("An answer that did not help:")[0].split("Write the whole")[0]


def test_repair_names_the_requirement_once_each_in_declared_order() -> None:
    run, tasks = _started(data=_two_rules())
    prompt = run.tasks(judged(run, tasks["line_total"], "return 0"))[
        "line_total"
    ].prompt
    named = prompt.split("The failed check is ")[1]
    assert named.startswith("`line_")
    assert "of function `line_total`" in named
    linked = named.split("It is linked to these requirements:\n")[1]
    assert linked.startswith(f"1. {_FIRST}\n2. {_SECOND}\nThis test fails.")


def test_repair_names_the_requirement_and_a_type_failure_stays_one() -> None:
    specs = contract()
    prompt = reducer.task_prompt(
        specs, "line_total", {}, type_error="artifact.py:1: error: refused"
    )
    assert f"The failed check is `{TYPE_CHECK}` of function `line_total`." in prompt
    assert "No requirement is linked to this check." in prompt
    assert "mypy --strict" in prompt
    assert "This test fails." not in prompt


def test_repair_record_survives_a_restart() -> None:
    run, tasks = _started()
    question = run.tasks(judged(run, tasks["line_total"], "return 0"))["line_total"]
    assert run.state is not None
    # What the runtime stores is what the orchestrator sends from.
    row = ModelGenerationRow(job_key="k", state="OPEN", run=run.state)
    read = ModelGenerationRow.model_validate_json(row.model_dump_json()).run
    assert read is not None
    record = read.repairs["line_total"]
    assert record.check_id in {"line_two", "line_one", "line_one_b"}
    assert record.question_digest == reducer.digest_of(question.prompt)
    assert record.answer_digest == reducer.digest_of("return 0")
    assert len(record.input_digest) == len(record.context_digest) == 64
    assert record.model == "recorded"
    assert "code_generation" in record.settings
    assert record.asked


def test_no_identical_question_twice_and_a_stuck_end_is_told_once() -> None:
    run, _ = _started()
    asked = _repairs(run, "line_total", ["return 0"])
    prompts = [a.prompt for a in asked]
    assert len(prompts) == len(set(prompts))
    (end,) = run.ended()
    assert end.outcome.value == "stuck"
    assert end.test
    assert "no new question" in end.error


def test_no_identical_question_twice_with_another_answer_in_between() -> None:
    run, _ = _started()
    asked = _repairs(run, "line_total", ["return 0", "return 1"])
    prompts = [a.prompt for a in asked]
    assert len(prompts) == len(set(prompts))
    seen = [_evidence(p) for p in prompts]
    assert max(seen.count(e) for e in seen) == 2
    assert len(run.ended()) == 1


def test_one_redraw_per_question_is_independent_and_never_renewed() -> None:
    run, _ = _started()
    asked = _repairs(run, "line_total", ["return 0"])
    seen = [_evidence(a.prompt) for a in asked]
    # Three failing checks, one first question and one second one each.
    assert sorted(seen.count(e) for e in set(seen)) == [2, 2, 2]
    for evidence in set(seen):
        second = [a.prompt for a in asked if _evidence(a.prompt) == evidence][1]
        assert "An answer that did not help" not in second
    assert run.state is not None
    assert sorted(run.state.repairs["line_total"].asked.values()) == [2, 2, 2]


def test_one_redraw_per_question_ignores_a_time_a_path_and_an_attempt() -> None:
    first = reducer.evidence_of("boom at /tmp/a1/m.py 2026-01-01T10:00:00Z attempt 1")
    again = reducer.evidence_of("boom at /tmp/b2/m.py 2026-02-02T11:11:11Z attempt 2")
    assert first == again
    assert reducer.evidence_of("returned 1") != reducer.evidence_of("returned 2")


def test_changed_context_may_ask_again_after_the_saved_answer_is_checked() -> None:
    run, tasks = _started()
    out = judged(run, tasks["cart_total"], "return 0")
    assert "cart_total" in run.tasks(out)
    assert run.state is not None
    moved = reducer._Run(run.state)
    moved.pending = {}
    moved.bodies["line_total"] = "return price * quantity"
    moved.bodies["discounted"] = "return amount - amount * percent // 100"
    gate = run.state.gates["function:cart_total"]
    moved.ask_next(gate, "cart_total", set(gate.errors))
    assert not [e for e in moved.emissions if isinstance(e, ModelDelegationRequest)]
    (check,) = [e for e in moved.emissions if isinstance(e, ModelTestRunRequest)]
    run.state = moved.state()
    done = run_tests(check)
    after = run.feed(done)
    assert "cart_total" in run.tasks(after)
    assert run.state.gates["function:cart_total"].tries == gate.tries
    # A second delivery spends nothing.
    before = run.state
    second = run.feed(done)
    assert second.dropped
    assert not second.emissions
    assert run.state == before


def test_changed_context_may_ask_again_and_a_missing_link_is_said() -> None:
    specs = contract()
    check = (
        specs.functions()["line_total"]
        .done[0]
        .model_copy(
            update={"id": "at_line_total", "expected": None, "returns_type": "int"}
        )
    )
    prompt = reducer.task_prompt(specs, "line_total", {}, check, "boom")
    assert "No requirement is linked to this check." in prompt
    assert f"1. {_FIRST}\nThis test fails." not in prompt


def _graded(module: str) -> Any:
    run, tasks = start()
    (request,) = run.tests(run.answer(tasks["line_total"], "return 0"))
    if module:
        request = request.model_copy(update={"module_source": module})
    handler = HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=60)
    )
    done = handler.handle(request.model_copy(update={"type_sources": ()}))
    return {r.check_id: r for r in done.results}


def test_typed_observation_of_a_failed_case() -> None:
    result = _graded("")["line_two"]
    seen = result.observation
    assert seen is not None
    assert seen.case == "line_two"
    assert [(a.name, a.type, a.value) for a in seen.arguments] == [
        ("price", "int", "3"),
        ("quantity", "int", "2"),
    ]
    assert seen.expected is not None
    assert seen.expected.value == "6"
    assert seen.received is not None
    assert (seen.received.type, seen.received.value) == ("int", "0")
    assert seen.error_class == "AssertionError"
    assert result.failure is EnumCheckFailure.ASSERTION
    assert not result.observation_missing
    raised = _graded(
        "def line_total(price: int, quantity: int) -> int:\n    raise KeyError(1)\n"
    )["line_two"].observation
    assert raised is not None
    assert (raised.error_class, raised.received) == ("KeyError", None)


def test_typed_observation_of_a_failed_case_is_said_to_be_absent() -> None:
    result = _graded("import no_such_module_here\n")["line_two"]
    assert not result.passed
    assert result.observation is None
    assert result.observation_missing
