# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Three gaps of the function generation loop, stated before they are built (OMN-28423).

A stored contract keeps its digest whatever order its store gives the keys back in (AC18); a
declared type the frame does not import is imported by a program (AC19); and a run that ended
unfinished is continued by a new pass that keeps what passed (AC20). Every case runs the real
reducer, orchestrator, read effect and test effect with recorded model answers.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.function_generation import (
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelTestRunRequest,
    job_key_of,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    _call,
    _check,
    _function,
    _int,
    _value,
    frame_of,
    pinned,
)
from tests.nodes.node_function_generation_reducer.next_pass_harness import (
    Loop,
    jsonb_order,
)

pytestmark = pytest.mark.unit

FIRST = UUID("11111111-0000-4000-8000-000000028423")
SECOND = UUID("22222222-0000-4000-8000-000000028423")


def _level(text: str, *checks: dict[str, object]) -> dict[str, object]:
    return {"requirements": [{"number": 1, "text": text}], "done": list(checks)}


def _contract_of(
    parts: dict[str, list[dict[str, object]]],
    levels: dict[str, dict[str, object]],
    workflow: dict[str, object],
    runtime: dict[str, object],
    imports: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "task": "A small calculator.",
        "imports": list(imports),
        "parts": [
            {"name": name, "functions": functions, "level": levels[name]}
            for name, functions in parts.items()
        ],
        "workflow": workflow,
        "runtime": runtime,
    }


# -- AC18 ----------------------------------------------------------------------


def _nested_data() -> dict[str, Any]:
    """A contract whose values hold an object inside an object, keys not in any sorted order."""
    value = {
        "level": "function",
        "item": "x",
        "blames": {"zz": "1", "a": "2"},
    }

    def gate(check_id: str) -> dict[str, object]:
        return _check(
            check_id,
            "gate_of",
            [1],
            {"item": _value("str", "x")},
            _value("ModelGateState", value),
        )

    function = _function(
        "gate_of",
        {"item": "str"},
        "ModelGateState",
        ["Return a function gate of item that blames zz with 1 and a with 2."],
        [gate("gate_x")],
        wrong="return None",
    )
    return _contract_of(
        {"gates": [function]},
        {"gates": _level("The gate is made.", gate("part_x"))},
        _level("The gate is made.", gate("flow_x")),
        _level("The gate is made.", gate("run_x")),
        imports=(
            "from omnimarket.models.function_generation.model_messages "
            "import ModelGateState",
        ),
    )


def _values_of(data: dict[str, Any]) -> dict[str, Any]:
    return data["parts"][0]["functions"][0]["done"][0]["expected"]["value"]


def _ended(loop: Loop, run_id: UUID) -> Any:
    ends = loop.ends(run_id)
    assert len(ends) == 1, f"the run did not end exactly once: {len(ends)} ends"
    return ends[0]


def _started(loop: Loop, data: dict[str, Any]) -> None:
    loop.run(FIRST, data, frame_of(data))


def test_contract_digest_survives_the_store_in_any_key_order() -> None:
    data = _nested_data()
    contract = pinned(data, frame_of(data))
    reordered = jsonb_order(contract.model_dump(mode="json"))
    assert isinstance(reordered, dict)
    read_back = type(contract).model_validate_json(json.dumps(reordered))
    value = _values_of(reordered)
    assert list(value["blames"]) == ["a", "zz"], "the fixture reorders nothing"

    assert read_back.digest() == contract.digest(), (
        "the same contract with its keys in another order has another digest"
    )


def test_contract_digest_survives_the_store_but_not_another_sequence_order() -> None:
    def check(values: list[int]) -> str:
        function = _function(
            "same",
            {"items": "list[int]"},
            "list[int]",
            ["Return items."],
            [
                _check(
                    "same_one",
                    "same",
                    [1],
                    {"items": _value("list[int]", values)},
                    _value("list[int]", values),
                )
            ],
        )
        level = _level("Same.", {**function["done"][0], "id": "part_one"})
        data = _contract_of(
            {"p": [function]},
            {"p": level},
            _level("Same.", {**function["done"][0], "id": "flow_one"}),
            _level("Same.", {**function["done"][0], "id": "run_one"}),
        )
        return pinned(data, frame_of(data)).digest()

    assert check([1, 2]) != check([2, 1])


def test_contract_digest_survives_the_store_and_the_run_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)

    _started(loop, _nested_data())

    ends = loop.ends(FIRST)
    assert not ends, f"a contract stored and read again was refused: {ends[0].error}"
    assert loop.functions_asked(FIRST) == ["gate_of"]


def test_contract_digest_survives_the_store_and_a_repeated_command_is_no_clash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    data = _nested_data()
    loop.hold_tests = True
    _started(loop, data)
    again = json.loads(json.dumps(jsonb_order(data)))

    loop.run(FIRST, again, frame_of(data))

    ends = loop.ends(FIRST)
    assert not ends, f"the same command was taken for another contract: {ends[0].error}"


def _held(loop: Loop, data: dict[str, Any]) -> ModelTestRunRequest:
    """A run whose first test is out, and that test."""
    loop.hold_tests = True
    _started(loop, data)
    (test_run,) = loop.held
    loop.hold_tests = False
    return test_run


def _edit_row(loop: Loop, run_id: UUID, **changed: object) -> None:
    row = loop.row(run_id)
    row["run"].update(changed)
    loop.rows[job_key_of(run_id)] = json.dumps(jsonb_order(row))


def test_contract_digest_survives_the_store_and_a_changed_value_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    test_run = _held(loop, _nested_data())
    stored = loop.row(FIRST)["run"]["contract"]
    _values_of(stored)["blames"]["zz"] = "9"
    _edit_row(loop, FIRST, contract=stored)

    loop.send(test_run)
    loop.send(test_run)

    end = _ended(loop, FIRST)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "digest" in end.error
    assert not loop.calls(FIRST)


def test_contract_digest_survives_the_store_and_an_old_digest_is_named_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    data = _nested_data()
    test_run = _held(loop, data)
    contract = pinned(data, frame_of(data))
    old = hashlib.sha256(contract.model_dump_json().encode()).hexdigest()
    _edit_row(loop, FIRST, contract_hash=old)

    loop.send(test_run)
    loop.send(test_run)

    ends = loop.ends(FIRST)
    assert len(ends) == 1, "a row under the old digest was not ended exactly once"
    assert ends[0].outcome is EnumRunOutcome.REFUSED
    assert "digest" in ends[0].error
    assert not loop.calls(FIRST)


# -- AC19 ----------------------------------------------------------------------

_DEFINING = "omnimarket.models.function_generation.model_messages"
_LINE = f"from {_DEFINING} import EnumCheckFailure"


def _result(name: str, failure: str) -> dict[str, object]:
    # The keys stand in the order a jsonb column returns them.
    value = {
        "error": "",
        "detail": "",
        "passed": False,
        "failure": failure,
        "check_id": name,
    }
    return _value("ModelCheckResult", value)


def _imports_data() -> dict[str, Any]:
    def results(function: str, failure: str) -> dict[str, object]:
        def check(check_id: str, name: str) -> dict[str, object]:
            return _check(
                check_id,
                function,
                [1],
                {"name": _value("str", name)},
                _result(name, failure),
            )

        return _function(
            function,
            {"name": "str"},
            "ModelCheckResult",
            [
                f"Return a ModelCheckResult of name that did not pass, with the failure "
                f"EnumCheckFailure.{failure.upper()}."
            ],
            [check(f"{function}_a", "a"), check(f"{function}_b", "b")],
            wrong="return None",
        )

    label = _function(
        "label",
        {"name": "str"},
        "str",
        ["Return the word check, a space, then name."],
        [
            _check(
                "label_a",
                "label",
                [1],
                {"name": _value("str", "a")},
                _value("str", "check a"),
            )
        ],
        wrong="return ''",
    )

    def done(check_id: str, of: dict[str, object]) -> dict[str, object]:
        return {**of["done"][0], "id": check_id}

    first = results("errored", "error")
    second = results("unrun", "not_run")
    return _contract_of(
        {"results": [first, second], "labels": [label]},
        {
            "results": _level("A result.", done("part_results", first)),
            "labels": _level("A label.", done("part_labels", label)),
        },
        _level("A label.", done("flow_label", label)),
        _level("A label.", done("run_label", label)),
        imports=("from omnimarket.models.function_generation import ModelCheckResult",),
    )


def _right(failure: str) -> str:
    return (
        "return ModelCheckResult(check_id=name, passed=False, "
        f"failure=EnumCheckFailure.{failure})"
    )


_LABEL = "return 'check ' + name"


def _import_run(monkeypatch: pytest.MonkeyPatch) -> Loop:
    loop = Loop(monkeypatch)
    data = _imports_data()
    loop.run(FIRST, data, frame_of(data))
    assert loop.functions_asked(FIRST) == ["errored", "unrun"], [
        e.error for e in loop.ends(FIRST)
    ]
    return loop


def test_missing_declared_import_is_added_to_both_bodies_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = _import_run(monkeypatch)
    errored, unrun = loop.call(FIRST, "errored"), loop.call(FIRST, "unrun")
    stored = loop.row(FIRST)["run"]

    # Both bodies are out for their test before either verdict arrives.
    loop.hold_tests = True
    loop.answer(errored, _right("ERROR"))
    loop.answer(unrun, _right("NOT_RUN"))
    for name, test_run in zip(("errored", "unrun"), list(loop.held), strict=True):
        loop.send(test_run)
        assert loop.functions_asked(FIRST) == ["errored", "unrun"], (
            "a body that only lacked an import of a declared type was asked of a model again"
        )
        assert (
            loop.row(FIRST)["run"]["gates"].get(f"function:{name}", {}).get("tries", 0)
            == 0
        ), "adding the import counted a try"
    again = loop.held[2:]
    assert [t.item for t in again] == ["errored", "unrun"], (
        "a body was not tested again with the import"
    )
    for test_run, failure in zip(again, ("ERROR", "NOT_RUN"), strict=True):
        assert test_run.module_source.splitlines().count(_LINE) == 1
        assert f"    {_right(failure)}\n" in test_run.module_source, (
            "the body was changed"
        )
    loop.hold_tests = False
    for test_run in again:
        loop.send(test_run)

    assert loop.functions_asked(FIRST) == ["errored", "unrun", "label"]
    loop.answer(loop.call(FIRST, "label"), _LABEL)

    end = _ended(loop, FIRST)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    assert end.module_source.splitlines().count(_LINE) == 1
    assert end.tries == 3
    assert end.contract_hash == stored["contract_hash"]
    run = loop.row(FIRST)["run"]
    assert run["frame_source"] == stored["frame_source"]
    assert run["contract"]["frame_digest"] == stored["contract"]["frame_digest"]
    assert not [v for v in loop.verdicts(FIRST) if v.unserved]


@pytest.mark.parametrize("name", ["EnumRunOutcome.STUCK", "Decimal('1')"])
def test_missing_declared_import_is_added_for_no_name_the_contract_does_not_declare(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = _import_run(monkeypatch)
    errored = loop.call(FIRST, "errored")
    unrun = loop.call(FIRST, "unrun")

    loop.answer(unrun, _right("NOT_RUN"))
    loop.answer(errored, f"return ModelCheckResult(check_id=name, passed={name})")

    assert loop.functions_asked(FIRST).count("errored") == 2, (
        "a name the contract declares nowhere was not left to the model"
    )
    assert loop.row(FIRST)["run"]["gates"]["function:errored"]["tries"] == 1
    for test_run in loop.tests(FIRST):
        assert "import EnumRunOutcome" not in test_run.module_source
    # The permitted name of the other function was still imported for it.
    assert loop.functions_asked(FIRST).count("unrun") == 1, (
        "a body that only lacked an import of a declared type was asked of a model again"
    )


# -- AC20 ----------------------------------------------------------------------

DOUBLE = "return value * 2"
INC = "return value + 1"
TOTAL = "return inc(double(value))"


def _on(function: str, check_id: str, given: int, wanted: int) -> dict[str, object]:
    return _check(check_id, function, [1], {"value": _int(given)}, _int(wanted))


def _leaf(name: str, rule: str, *cases: tuple[int, int]) -> dict[str, object]:
    checks = [_on(name, f"{name}_{i}", g, w) for i, (g, w) in enumerate(cases)]
    return _function(name, {"value": "int"}, "int", [rule], checks)


def _double() -> dict[str, object]:
    return _leaf("double", "Return twice value.", (3, 6), (6, 12))


def _inc() -> dict[str, object]:
    return _leaf("inc", "Return value plus one.", (6, 7), (2, 3))


def _total() -> dict[str, object]:
    stated = [_call("double", value=_int(3)), _call("inc", value=_int(6))]
    check = _check(
        "total_three",
        "total",
        [1],
        {"value": _int(3)},
        _int(7),
        calls=stated,
    )
    return _function(
        "total",
        {"value": "int"},
        "int",
        ["Return inc of double of value."],
        [check],
        calls=("double", "inc"),
    )


def _sums_data() -> dict[str, Any]:
    return _contract_of(
        {"numbers": [_double(), _inc()], "sums": [_total()]},
        {
            "numbers": _level("Doubles.", _on("double", "part_double", 5, 10)),
            "sums": _level("Sums.", _on("total", "part_total", 5, 11)),
        },
        _level("Sums.", _on("total", "flow_total", 4, 9)),
        _level("Sums.", _on("total", "run_total", 10, 21)),
    )


def _earlier_unfinished(loop: Loop) -> None:
    """double and inc pass; total does not, and the run closes."""
    data = _sums_data()
    loop.max_tries = 1
    loop.run(FIRST, data, frame_of(data))
    loop.answer(loop.call(FIRST, "double"), DOUBLE, (100, 10))
    loop.answer(loop.call(FIRST, "inc"), INC, (200, 20))
    loop.answer(loop.call(FIRST, "total"), "return value", (400, 40))
    end = _ended(loop, FIRST)
    assert end.outcome is EnumRunOutcome.STUCK, end.error
    assert set(loop.row(FIRST)["run"]["ready"]) == {"double", "inc"}
    loop.max_tries = 3


def _next(loop: Loop, data: dict[str, Any] | None = None, **named: object) -> None:
    data = data or _sums_data()
    loop.run(SECOND, data, frame_of(data), continues_run_id=FIRST, **named)


def _leaves(value: object) -> list[object]:
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in (k, *_leaves(v))]
    if isinstance(value, list):
        return [x for v in value for x in (_leaves(v) if v else [])]
    return [value]


def _lists(value: object) -> list[list[object]]:
    if isinstance(value, dict):
        return [x for v in value.values() for x in _lists(v)]
    if isinstance(value, list):
        return [value, *(x for v in value for x in _lists(v))]
    return []


def _names(end: Any, *functions: str) -> bool:
    said = end.model_dump(mode="json")
    wanted = sorted(functions)
    return any(
        all(isinstance(x, str) for x in found) and sorted(found) == wanted
        for found in _lists(said)
    )


def test_next_pass_keeps_what_passed_and_asks_only_for_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    _earlier_unfinished(loop)
    earlier_row = loop.rows[job_key_of(FIRST)]
    loop.queries.clear()

    _next(loop)

    assert loop.functions_asked(SECOND) == ["total"], (
        "a function that passed in the earlier run was asked of a model again"
    )
    wanted = {str(FIRST), job_key_of(FIRST)}
    assert any(wanted & {str(a) for a in args} for _, args in loop.queries), (
        "the earlier run was not read by its key over the read effect's connection"
    )
    before = loop.seen.index(loop.calls(SECOND)[0])
    tested = [t for t in loop.seen[:before] if isinstance(t, ModelTestRunRequest)]
    joined = [
        t for t in tested if t.run_id == SECOND and t.level is EnumGenerationLevel.PART
    ]
    assert joined, "the kept functions were not tested again in the joined part"
    for body in (DOUBLE, INC):
        assert f"    {body}\n" in joined[0].module_source

    loop.answer(loop.call(SECOND, "total"), TOTAL, (5, 3))

    end = _ended(loop, SECOND)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    for name, body in (("double", DOUBLE), ("inc", INC)):
        assert f"def {name}(value: int) -> int:\n    {body}\n" in end.module_source, (
            f"the kept {name} is not the earlier one byte for byte"
        )
    assert str(FIRST) in end.model_dump_json(), "the end names no earlier run"
    assert _names(end, "double", "inc"), "the end names no kept functions"
    said = _leaves(end.model_dump(mode="json"))
    for count in (5, 3, 705, 73):
        assert count in said, f"the end does not say {count} tokens"
    assert loop.rows[job_key_of(FIRST)] == earlier_row, "the earlier row was written"


def test_next_pass_keeps_what_passed_and_a_spent_budget_asks_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    _earlier_unfinished(loop)

    _next(loop, token_budget=1)

    assert not loop.calls(SECOND), "a model was called with the budget used up"
    # A test of a planted wrong body names the function too, so look for the body.
    for body in (DOUBLE, INC):
        assert any(f"    {body}\n" in t.module_source for t in loop.tests(SECOND)), (
            "the kept functions were not tested"
        )
    end = _ended(loop, SECOND)
    assert end.outcome is not EnumRunOutcome.TESTS_PASSED
    assert _names(end, "double", "inc"), "the end names no kept functions"
    said = _leaves(end.model_dump(mode="json"))
    assert {700, 70} <= set(said), "the tokens of the earlier pass are lost"


def _open_run(loop: Loop) -> None:
    data = _sums_data()
    loop.run(FIRST, data, frame_of(data))
    loop.answer(loop.call(FIRST, "double"), DOUBLE)


@pytest.mark.parametrize("fault", ["open", "unknown", "other_task", "unreadable"])
def test_next_pass_keeps_what_passed_and_refuses_an_earlier_run_it_cannot_take(
    fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = Loop(monkeypatch)
    data = _sums_data()
    if fault == "open":
        _open_run(loop)
    elif fault != "unknown":
        _earlier_unfinished(loop)
    if fault == "other_task":
        data["task"] = "Another calculator."
    if fault == "unreadable":
        row = loop.row(FIRST)
        row["run"] = {"run_id": str(FIRST), "state_version": 2, "bodies": 7}
        loop.rows[job_key_of(FIRST)] = json.dumps(row)

    _next(loop, data)

    assert not loop.calls(SECOND), f"a model was called for a {fault} earlier run"
    end = _ended(loop, SECOND)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert str(FIRST) in end.model_dump_json(), "the refusal names no earlier run"


def test_next_pass_keeps_what_passed_and_tests_the_joined_levels_when_all_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(monkeypatch)
    data = _sums_data()
    loop.run(FIRST, data, frame_of(data))
    loop.answer(loop.call(FIRST, "double"), DOUBLE)
    loop.answer(loop.call(FIRST, "inc"), INC)
    loop.answer(loop.call(FIRST, "total"), TOTAL)
    first = _ended(loop, FIRST)
    assert first.outcome is EnumRunOutcome.TESTS_PASSED, first.error

    _next(loop)

    assert not loop.calls(SECOND), "a kept function was asked of a model again"
    levels = {(t.level, t.item) for t in loop.tests(SECOND)}
    assert {
        (EnumGenerationLevel.PART, "numbers"),
        (EnumGenerationLevel.PART, "sums"),
        (EnumGenerationLevel.WORKFLOW, "workflow"),
    } <= levels
    end = _ended(loop, SECOND)
    assert end.outcome is EnumRunOutcome.TESTS_PASSED, end.error
    assert end.module_source == first.module_source
