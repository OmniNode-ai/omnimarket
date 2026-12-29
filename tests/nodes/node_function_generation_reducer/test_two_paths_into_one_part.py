# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A part reached over two dependency paths is joined and proven once, after every path into it (OMN-28637).

The parts are one function each, ``x -> int``. A contract lists them in any order; the dependencies are the calls
a function declares, exercised by its checks or not.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumRunOutcome,
    ModelGenerationContract,
    ModelGenerationTaskRequested,
    ModelTestRunRequest,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    handler_function_generation_reducer as reducer_module,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    frame_of,
    pinned,
    request_for,
    run_tests,
)
from tests.nodes.node_function_generation_reducer.test_function_loop import (
    Run,
    proofs,
)


def _int(value: int) -> dict[str, object]:
    return {"type": "int", "value": value}


def _case(check_id: str, function: str, x: int, expected: int) -> dict[str, Any]:
    return {
        "id": check_id,
        "function": function,
        "requirements": [1],
        "arguments": [{"name": "x", "value": _int(x)}],
        "expected": _int(expected),
        "source": "rule",
    }


def _value_of(name: str, calls: Mapping[str, Sequence[str]], x: int) -> int:
    """The right body: one more than x without callees, the sum of the callees otherwise."""
    if not calls[name]:
        return x + 1
    return sum(_value_of(c, calls, x) for c in calls[name])


def _body(name: str, calls: Mapping[str, Sequence[str]], hidden: Sequence[str]) -> str:
    if not calls[name]:
        return "return x + 1"
    terms = " + ".join(f"{c}(x)" for c in calls[name])
    if name in hidden:
        # The callee is declared and no check reaches it: only large inputs go there.
        return f"return {terms} if x > 100 else {_value_of(name, calls, 1) - 1} + x"
    return f"return {terms}"


def _data(
    calls: Mapping[str, Sequence[str]], hidden: Sequence[str] = ()
) -> dict[str, Any]:
    """One part per function, listed in the order of ``calls``."""
    parts = []
    for name, callees in calls.items():
        stated: dict[str, Any] = {}
        if callees:
            stated["calls"] = (
                []
                if name in hidden
                else [
                    {"function": c, "arguments": [{"name": "x", "value": _int(1)}]}
                    for c in callees
                ]
            )
        parts.append(
            {
                "name": f"p_{name}",
                "functions": [
                    {
                        "name": name,
                        "parameters": [{"name": "x", "type": "int"}],
                        "result": "int",
                        "calls": list(callees),
                        "requirements": [{"number": 1, "text": f"Compute {name}."}],
                        "done": [
                            {
                                **_case(
                                    f"c_{name}", name, 1, _value_of(name, calls, 1)
                                ),
                                **stated,
                            }
                        ],
                        "wrong_body": "return 0",
                    }
                ],
                "level": {
                    "requirements": [{"number": 1, "text": f"{name} joins."}],
                    "done": [_case(f"part_{name}", name, 2, _value_of(name, calls, 2))],
                },
            }
        )
    top = next(n for n in calls if not any(n in c for c in calls.values()))
    levels = {
        key: {
            "requirements": [{"number": 1, "text": f"{key} answers."}],
            "done": [_case(f"{key}_one", top, x, _value_of(top, calls, x))],
        }
        for key, x in (("workflow", 3), ("runtime", 4))
    }
    return {"task": "Count over a graph of functions.", "parts": parts, **levels}


# The shared part and everything that reaches it.
DIAMOND = {
    "base": (),
    "left": ("base",),
    "right": ("base",),
    "join": ("left", "right"),
}
UNEVEN = {
    "base": (),
    "mid_a": ("base",),
    "mid_b": ("mid_a",),
    "join": ("mid_b", "base"),
}
TWO_DIAMONDS = {
    "base_a": (),
    "shared": (),
    "base_c": (),
    "top_one": ("base_a", "shared"),
    "top_two": ("shared", "base_c"),
    "apex": ("top_one", "top_two"),
}
# The same diamond, listed with the join before its second path.
UNORDERED = {
    "base": (),
    "left": ("base",),
    "join": ("left", "right"),
    "right": ("base",),
}
GRAPHS = {
    "diamond": DIAMOND,
    "uneven": UNEVEN,
    "two_diamonds": TWO_DIAMONDS,
    "unordered": UNORDERED,
}


class Played:
    """One run driven to its end; every part test in the order it was sent."""

    def __init__(
        self,
        calls: Mapping[str, Sequence[str]],
        hidden: Sequence[str] = (),
        wrong_first: Mapping[str, str] | None = None,
    ) -> None:
        self.calls = calls
        data = _data(calls, hidden)
        frame = frame_of(data)
        self.contract: ModelGenerationContract = pinned(data, frame)
        self.run = Run()
        self.levels: list[tuple[str, str, bool]] = []
        self.asked: dict[str, int] = {}
        wrong = dict(wrong_first or {})
        out = proofs(self.run, self.run.feed(request_for(data)))
        queue = list(self.run.tasks(out).items())
        tests: list[ModelTestRunRequest] = self.run.tests(out)
        while (queue or tests) and not self.run.ended():
            if tests:
                test_run = tests.pop(0)
                result = run_tests(test_run)
                if not self._is_proof(test_run):
                    passed = all(
                        r.passed for r in result.results if r.check_id != TYPE_CHECK
                    )
                    if test_run.level.value != "function":
                        self.levels.append(
                            (test_run.level.value, test_run.item, passed)
                        )
                out = self.run.feed(result)
            else:
                name, task = queue.pop(0)
                self.asked[name] = self.asked.get(name, 0) + 1
                right = _body(name, calls, hidden)
                body = wrong.pop(name) if name in wrong else right
                out = self.run.answer(task, body)
            tests.extend(self.run.tests(out))
            queue.extend(self.run.tasks(out).items())

    def _is_proof(self, test_run: ModelTestRunRequest) -> bool:
        assert self.run.state is not None
        call = self.run.state.pending.get(str(test_run.correlation_id))
        return bool(getattr(call, "confirm", False))

    def part_tests(self) -> list[str]:
        return [item for level, item, _ in self.levels if level == "part"]

    def outcome(self) -> EnumRunOutcome:
        (end,) = self.run.ended()
        return end.outcome


@pytest.mark.parametrize("graph", list(GRAPHS))
def test_two_paths_into_one_part_each_part_is_joined_and_proven_once(
    graph: str,
) -> None:
    calls = GRAPHS[graph]
    played = Played(calls)
    assert played.outcome() is EnumRunOutcome.TESTS_PASSED
    tested = played.part_tests()
    assert sorted(tested) == sorted(f"p_{name}" for name in calls)
    assert all(passed for _, _, passed in played.levels)
    for name, callees in calls.items():
        for callee in callees:
            assert tested.index(f"p_{callee}") < tested.index(f"p_{name}")
    assert [level for level, _, _ in played.levels][-1] == "workflow"


# ``base`` passes its own check and its part's, and crashes on the workflow's input.
_BASE_CRASHES = "return x + 1 if x != 3 else int('boom')"


@pytest.mark.parametrize("hidden", [(), ("left",)], ids=["exercised", "unexercised"])
def test_two_paths_into_one_part_a_repair_from_above_stales_the_shared_part_once(
    hidden: tuple[str, ...],
) -> None:
    """Every part that reaches the repaired function is tested once again, by declared calls."""
    played = Played(DIAMOND, hidden, wrong_first={"base": _BASE_CRASHES})
    assert played.outcome() is EnumRunOutcome.TESTS_PASSED
    assert played.asked["base"] == 2
    failed = next(
        i
        for i, (level, _, ok) in enumerate(played.levels)
        if level == "workflow" and not ok
    )
    after = [item for level, item, _ in played.levels[failed + 1 :] if level == "part"]
    assert after == ["p_base", "p_left", "p_right", "p_join"]


@pytest.mark.parametrize("hidden", [(), ("left",)], ids=["exercised", "unexercised"])
def test_two_paths_into_one_part_a_whole_answer_stales_the_shared_part(
    hidden: tuple[str, ...],
) -> None:
    """The second repair caller: an accepted whole part opens every part that reaches it."""
    played = Played(DIAMOND, hidden)
    assert played.run.state is not None
    state = played.run.state.model_copy(update={"outcome": None, "pending": {}})
    again = reducer_module._Run(state)
    again.whole_bodies = {"base": "return 1 + x"}
    again.accept_whole()
    open_parts = {
        g.item
        for g in again.gates.values()
        if g.level.value == "part" and g.status.value == "open"
    }
    assert open_parts == {"p_base", "p_left", "p_right", "p_join"}
    assert all(not again.gates[f"part:{item}"].passing for item in open_parts)
    asked = [
        e.item
        for e in again.emissions
        if isinstance(e, ModelTestRunRequest) and e.level.value == "part"
    ]
    assert asked == ["p_base"]


def _announced(
    data: dict[str, Any], wrong: dict[str, str], silent: Sequence[int] = ()
) -> list[tuple[str, str]]:
    """(function, part) of every task event of one run; ``silent`` asks get an answer refused."""
    calls = DIAMOND
    run = Run()
    out = proofs(run, run.feed(request_for(data)))
    seen: list[tuple[str, str]] = []
    queue: list[tuple[str, Any]] = []
    tests = run.tests(out)
    while True:
        queue.extend(run.tasks(out).items())
        seen.extend(
            (e.function, e.part)
            for e in out.emissions
            if isinstance(e, ModelGenerationTaskRequested)
        )
        if run.ended() or not (tests or queue):
            return seen
        if tests:
            out = run.feed(run_tests(tests.pop(0)))
        else:
            name, task = queue.pop(0)
            body = wrong.pop(name) if name in wrong else _body(name, calls, ())
            asks = sum(1 for function, _ in seen if function == name)
            out = run.answer(
                task, "" if (name, asks) in {("base", i) for i in silent} else body
            )
        tests.extend(run.tests(out))


def test_two_paths_into_one_part_a_later_ask_names_the_part_of_its_function() -> None:
    """A repair and its second asking, after the loop has moved on to the last part."""
    seen = _announced(_data(DIAMOND), {"base": _BASE_CRASHES}, silent=(2,))
    assert [part for function, part in seen if function == "base"] == ["p_base"] * 3
    assert all(part == f"p_{function}" for function, part in seen)


def test_two_paths_into_one_part_a_whole_ask_names_the_part_it_asks_for() -> None:
    """The one ask for a whole part, and its second asking, with the loop on the last part."""
    played = Played(DIAMOND)
    assert played.run.state is not None
    state = played.run.state.model_copy(update={"outcome": None, "pending": {}})
    again = reducer_module._Run(state)
    gate = again.gates["part:p_base"].model_copy(update={"history": ("v1#part_base",)})
    again.put_gate(gate)

    again.start_whole(gate, "base")
    (call,) = again.pending.values()
    again.pending.clear()
    again.unserved(call, "the call ended without an answer")

    parts = [
        e.part for e in again.emissions if isinstance(e, ModelGenerationTaskRequested)
    ]
    assert parts == ["p_base", "p_base"]
