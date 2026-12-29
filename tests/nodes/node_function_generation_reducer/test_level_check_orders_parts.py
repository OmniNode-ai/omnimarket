# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A part whose level check calls into another part waits for it and follows its repairs (OMN-28637)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.function_generation import (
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
from tests.nodes.node_function_generation_reducer.test_two_paths_into_one_part import (
    _case,
    _data,
)

pytestmark = pytest.mark.unit

# ``top`` is listed first and declares no call; only its level check reaches ``low``.
_CALLS: dict[str, tuple[str, ...]] = {"top": (), "low": ()}


def _level_calls_low() -> dict[str, Any]:
    data = _data(_CALLS)
    data["parts"][0]["level"]["done"] = [_case("part_top", "low", 2, 3)]
    return data


def _play(*, stop_at_first_part: bool = False) -> tuple[Run, list[str]]:
    """Drive the run; the part tests in the order they were sent."""
    data = _level_calls_low()
    pinned(data, frame_of(data))
    run = Run()
    out = proofs(run, run.feed(request_for(data)))
    queue = list(run.tasks(out).items())
    tests: list[ModelTestRunRequest] = run.tests(out)
    parts: list[str] = []
    while (queue or tests) and not run.ended():
        if tests:
            test_run = tests.pop(0)
            assert run.state is not None
            call = run.state.pending.get(str(test_run.correlation_id))
            result = run_tests(test_run)
            if test_run.level.value == "part" and not getattr(call, "confirm", False):
                parts.append(test_run.item)
                if stop_at_first_part:
                    break
            out = run.feed(result)
        else:
            _, task = queue.pop(0)
            out = run.answer(task, "return x + 1")
        tests.extend(run.tests(out))
        queue.extend(run.tasks(out).items())
    return run, parts


def test_a_part_waits_for_the_part_its_level_check_calls() -> None:
    _, first = _play(stop_at_first_part=True)

    assert first == ["p_low"], "p_top was joined before the part its level check calls"
    _, parts = _play()
    assert parts == ["p_low", "p_top"]


def test_a_repair_stales_the_part_whose_level_check_calls_the_function() -> None:
    run, _ = _play()
    assert run.state is not None
    state = run.state.model_copy(update={"outcome": None, "pending": {}})
    again = reducer_module._Run(state)
    again.whole_bodies = {"low": "return 1 + x"}

    again.accept_whole()

    opened = {
        gate.item
        for gate in again.gates.values()
        if gate.level.value == "part" and gate.status.value == "open"
    }
    assert opened == {"p_low", "p_top"}, (
        "a part whose level check calls it kept passing"
    )
