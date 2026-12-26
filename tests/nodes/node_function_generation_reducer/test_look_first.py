# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A generation run looks for a present part before any model call (OMN-28527)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationContract,
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    HandlerFunctionGenerationReducer,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    contract_data,
    run_request,
    run_tests,
)

pytestmark = pytest.mark.unit

_LIMITS = ModelFunctionGenerationOverlay(
    max_tries_without_progress=3, max_unserved_calls=2, max_call_wait_seconds=60
)
# A present public function of a node in this repository, with a known result.
_FOUND = "node_auth_provision_effect"
_PRESENT = {
    "node": _FOUND,
    "module": "handlers.slug_rules",
    "name": "derive_slug_from_email",
}


def _slug_part(decision: str, **extra: Any) -> dict[str, Any]:
    """One part with one function that the present ``derive_slug_from_email`` already does."""
    check = {
        "id": "slug_dot",
        "function": "slug_of",
        "requirements": [1],
        "arguments": [
            {"name": "email", "value": {"type": "str", "value": "Ab.Cd@x.io"}}
        ],
        "expected": {"type": "str", "value": "ab-cd"},
        "source": "recorded_data",
    }
    level = {
        "requirements": [{"number": 1, "text": "The slug of an email address."}],
        "done": [check],
    }
    function = {
        "name": "slug_of",
        "parameters": [{"name": "email", "type": "str"}],
        "result": "str",
        "wrong_body": "return ''",
        **level,
    }
    return {
        "name": "slugs",
        "look_first": {"decision": decision, "found": [_FOUND], **extra},
        "functions": [function],
        "level": {
            "requirements": level["requirements"],
            "done": [{**check, "id": "slug_part"}],
        },
    }


def _contract(part: dict[str, Any], **change: Any) -> dict[str, Any]:
    def flow(name: str) -> dict[str, Any]:
        check = {**part["level"]["done"][0], "id": name}
        return {"requirements": part["level"]["requirements"], "done": [check]}

    return {
        "task": "Name a tenant from an email address.",
        "parts": [{**part, **change}],
        "workflow": flow("slug_flow"),
        "runtime": flow("slug_run"),
    }


def _reuse() -> dict[str, Any]:
    return _slug_part(
        "reuse",
        answers=[{"node": _FOUND, "reason": "It already makes the slug."}],
        uses=[{"function": "slug_of", **_PRESENT}],
    )


def _start(data: dict[str, Any]) -> ModelGenerationReduceOutput:
    request = run_request().model_copy(
        update={"contract": ModelGenerationContract.model_validate(data)}
    )
    return HandlerFunctionGenerationReducer().handle(
        ModelGenerationReduceInput(state=None, message=request, limits=_LIMITS)
    )


def _drive(
    data: dict[str, Any], failing_body: bool = False
) -> tuple[list[object], ModelGenerationEnded]:
    """Run every test the reducer asks for; record everything it sends."""
    reducer = HandlerFunctionGenerationReducer()
    out = _start(data)
    sent: list[object] = list(out.emissions)
    queue = [e for e in out.emissions if isinstance(e, ModelTestRunRequest)]
    while queue:
        results = run_tests(queue.pop(0))
        out = reducer.handle(
            ModelGenerationReduceInput(state=out.state, message=results)
        )
        sent.extend(out.emissions)
        queue.extend(e for e in out.emissions if isinstance(e, ModelTestRunRequest))
    (ended,) = [e for e in sent if isinstance(e, ModelGenerationEnded)]
    return sent, ended


def _models_asked(sent: list[object]) -> list[ModelDelegationRequest]:
    return [e for e in sent if isinstance(e, ModelDelegationRequest)]


def _answer(node: str, reason: str) -> list[dict[str, str]]:
    return [{"node": node, "reason": reason}]


@pytest.mark.parametrize(
    ("look", "words"),
    [
        (None, "no decision"),
        ({"decision": "new", "found": [_FOUND]}, "new while a find is unanswered"),
        (
            {"decision": "new", "found": [_FOUND], "answers": _answer(_FOUND, "  ")},
            "new while a find is unanswered",
        ),
        (
            {
                "decision": "extend",
                "found": [_FOUND],
                "uses": [{"function": "slug_of", **_PRESENT}],
            },
            "a find has no written reason",
        ),
        (
            {"decision": "reuse", "found": [], "uses": []},
            "reuse names no function it uses",
        ),
        (
            {"decision": "compose", "found": []},
            "compose names no function it uses",
        ),
        (
            {
                "decision": "new",
                "found": [],
                "uses": [{"function": "slug_of", **_PRESENT}],
            },
            "new uses a present function",
        ),
        (
            {
                "decision": "reuse",
                "found": [],
                "uses": [{"function": "other", **_PRESENT}],
            },
            "not a function of the part",
        ),
    ],
)
def test_no_code_without_a_decision(look: dict[str, Any] | None, words: str) -> None:
    started = _start(_contract(_slug_part("new"), look_first=look))
    (ended,) = started.emissions
    assert isinstance(ended, ModelGenerationEnded)
    assert ended.outcome is EnumRunOutcome.REFUSED
    assert ended.item == "slugs"
    assert words in ended.error


@pytest.mark.parametrize(
    "missing",
    [{"node": "node_no_such_part_compute"}, {"name": "no_such_function"}],
)
def test_no_code_without_a_decision_that_names_something_present(
    missing: dict[str, str],
) -> None:
    part = _reuse()
    part["look_first"]["uses"] = [{"function": "slug_of", **_PRESENT, **missing}]
    sent, ended = _drive(_contract(part))
    assert not _models_asked(sent)
    assert ended.outcome is EnumRunOutcome.REFUSED
    assert "does not import" in ended.error


def test_reuse_sends_no_model_call() -> None:
    sent, ended = _drive(_contract(_reuse()))
    assert not _models_asked(sent)
    assert ended.outcome is EnumRunOutcome.WORKS
    assert "derive_slug_from_email as _reused" in ended.module_source
    levels = {
        (e.level.value, e.item) for e in sent if isinstance(e, ModelTestRunRequest)
    }
    assert {("function", "slug_of"), ("part", "slugs")} <= levels
    # The reused body itself passes the function's own tests, as a written one would.
    assert any(
        e.level.value == "function" and "as _reused" in e.module_source
        for e in sent
        if isinstance(e, ModelTestRunRequest)
    )


def test_reuse_sends_no_model_call_even_when_its_tests_fail() -> None:
    part = _reuse()
    part["functions"][0]["done"][0]["expected"]["value"] = "another"
    sent, ended = _drive(_contract(part))
    assert not _models_asked(sent)
    assert ended.outcome is EnumRunOutcome.STUCK
    assert ended.function == "slug_of"


def test_reuse_sends_no_model_call_and_compose_asks_only_for_the_rest() -> None:
    data = contract_data()
    part = data["parts"][0]
    part["look_first"] = {
        "decision": "compose",
        "found": [],
        "uses": [
            {
                "function": "line_total",
                **_PRESENT,
            }
        ],
    }
    started = _start(data)
    (imports,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    going = HandlerFunctionGenerationReducer().handle(
        ModelGenerationReduceInput(state=started.state, message=run_tests(imports))
    )
    assert going.state is not None
    asked = {call.function for call in going.state.pending.values() if call.delegation}
    assert asked == {"discounted", "cart_total"}


def test_reuse_sends_no_model_call_but_extend_still_writes_the_part() -> None:
    part = _reuse()
    part["look_first"]["decision"] = "extend"
    started = _start(_contract(part))
    (imports,) = [e for e in started.emissions if isinstance(e, ModelTestRunRequest)]
    going = HandlerFunctionGenerationReducer().handle(
        ModelGenerationReduceInput(state=started.state, message=run_tests(imports))
    )
    assert [e for e in going.emissions if isinstance(e, ModelDelegationRequest)]


def test_no_code_without_a_decision_for_every_function_of_a_reused_part() -> None:
    data = contract_data()
    data["parts"][0]["look_first"] = {
        "decision": "reuse",
        "found": [],
        "uses": [{"function": "line_total", **_PRESENT}],
    }
    (ended,) = _start(data).emissions
    assert isinstance(ended, ModelGenerationEnded)
    assert "reuse leaves a function unwired" in ended.error
