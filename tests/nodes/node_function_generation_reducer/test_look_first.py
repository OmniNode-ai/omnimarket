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
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelTestRunRequest,
)
from omnimarket.models.function_generation.model_look_first import (
    ModelSearchReceipt,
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
    searched,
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


def _start(
    data: dict[str, Any], searches: tuple[ModelSearchReceipt, ...] | None = None
) -> ModelGenerationReduceOutput:
    contract, stored = searched(data)
    request = run_request().model_copy(
        update={
            "contract": contract,
            "searches": stored if searches is None else searches,
        }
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
                "zero_reason": "No node makes this.",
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
    use = {"function": "slug_of", **_PRESENT, **missing}
    part["look_first"]["uses"] = [use]
    part["look_first"]["answers"] += _answer(use["node"], "The author names it.")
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
        "answers": _answer(_FOUND, "The author names it."),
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


def _new_part(name: str, found: list[str]) -> dict[str, Any]:
    part = _slug_part("new", answers=[_answer(n, "Another job.")[0] for n in found])
    part["name"] = name
    part["look_first"]["found"] = found
    part["look_first"]["zero_reason"] = "No node makes this."
    return part


def _refusal(
    data: dict[str, Any], searches: tuple[ModelSearchReceipt, ...] | None = None
) -> str:
    emissions = _start(data, searches).emissions
    ended = emissions[0]
    assert isinstance(ended, ModelGenerationEnded), "the run was not refused"
    assert ended.outcome is EnumRunOutcome.REFUSED
    assert not _models_asked([ended])
    return ended.error


def _with_receipt(
    data: dict[str, Any], change: Any
) -> tuple[dict[str, Any], tuple[ModelSearchReceipt, ...]]:
    """The contract with its first part's receipt changed, and the stored output as it was."""
    contract, stored = searched(data)
    out = contract.model_dump(mode="json")
    look = out["parts"][0]["look_first"]
    look["receipt"] = change(look["receipt"])
    return out, stored


def _other_part() -> dict[str, Any]:
    part = _new_part("tags", [_FOUND])
    part["level"]["requirements"] = [{"number": 1, "text": "The tag of a price."}]
    part["functions"][0]["requirements"] = part["level"]["requirements"]
    return part


@pytest.mark.parametrize("found", [[_FOUND], []], ids=["candidates", "both-empty"])
def test_receipt_belongs_to_this_part_and_not_to_another(found: list[str]) -> None:
    mine = _new_part("slugs", found)
    theirs = _other_part()
    theirs["look_first"]["found"] = found
    _, (receipt,) = searched(_contract(theirs))
    data = _contract(mine)
    as_is, _ = _with_receipt(data, lambda _: receipt.model_dump(mode="json"))
    assert "another part" in _refusal(as_is, (receipt,))
    renamed = {**receipt.model_dump(mode="json"), "part": "slugs"}
    moved, _ = _with_receipt(data, lambda _: renamed)
    assert "digest is not this part's" in _refusal(
        moved, (ModelSearchReceipt.model_validate(renamed),)
    )


@pytest.mark.parametrize("where", ["requirement", "interface", "errors"])
def test_receipt_belongs_to_this_part_as_it_now_is(where: str) -> None:
    contract, stored = searched(_contract(_new_part("slugs", [_FOUND])))
    data = contract.model_dump(mode="json")
    function = data["parts"][0]["functions"][0]
    if where == "requirement":
        function["requirements"][0]["text"] = "The slug of a tenant name."
    elif where == "interface":
        function["parameters"][0]["name"] = "address"
        for check in [
            *function["done"],
            *data["parts"][0]["level"]["done"],
            *data["workflow"]["done"],
            *data["runtime"]["done"],
        ]:
            check["arguments"][0]["name"] = "address"
    else:
        function["errors"] = ["ValueError"]
    assert "changed after the search" in _refusal(data, stored)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository", "another"),
        ("commit", "b" * 40),
        ("list_digest", "0" * 64),
        ("candidates", []),
        ("k", 9),
        ("state", "complete_zero"),
    ],
)
def test_receipt_belongs_to_this_part_and_matches_the_stored_output(
    field: str, value: object
) -> None:
    changed, stored = _with_receipt(
        _contract(_new_part("slugs", [_FOUND])),
        lambda r: {**r, field: value},
    )
    error = _refusal(changed, stored)
    assert f"differs from the stored search output: {field}" in error


def test_receipt_belongs_to_this_part_and_must_exist() -> None:
    data = _contract(_new_part("slugs", [_FOUND]))
    missing, stored = _with_receipt(data, lambda _: None)
    assert "no search receipt" in _refusal(missing, stored)
    contract, _ = searched(data)
    assert "0 stored search outputs" in _refusal(contract.model_dump(mode="json"), ())


@pytest.mark.parametrize(
    ("state", "found", "unreadable"),
    [
        ("unread", [], []),
        ("partial", [_FOUND], []),
        ("complete", [_FOUND], ["src/x/contract.yaml"]),
    ],
)
def test_receipt_belongs_to_this_part_only_when_the_list_is_whole(
    state: str, found: list[str], unreadable: list[str]
) -> None:
    contract, (stored,) = searched(_contract(_new_part("slugs", found)))
    broken = {
        **stored.model_dump(mode="json"),
        "state": state,
        "unreadable": unreadable,
    }
    data = contract.model_dump(mode="json")
    data["parts"][0]["look_first"]["receipt"] = broken
    assert "not whole" in _refusal(data, (ModelSearchReceipt.model_validate(broken),))


@pytest.mark.parametrize(
    ("state", "found"), [("complete", []), ("complete_zero", [_FOUND])]
)
def test_receipt_belongs_to_this_part_with_a_state_that_fits(
    state: str, found: list[str]
) -> None:
    contract, (stored,) = searched(_contract(_new_part("slugs", found)))
    odd = {**stored.model_dump(mode="json"), "state": state}
    data = contract.model_dump(mode="json")
    data["parts"][0]["look_first"]["receipt"] = odd
    error = _refusal(data, (ModelSearchReceipt.model_validate(odd),))
    assert f"a {state} search with" in error


def test_receipt_belongs_to_this_part_and_zero_needs_a_reason() -> None:
    part = _new_part("slugs", [])
    part["look_first"]["zero_reason"] = "  "
    assert "no candidate has no written reason" in _refusal(_contract(part))


def test_receipt_belongs_to_this_part_and_names_every_used_node() -> None:
    part = _reuse()
    part["look_first"]["found"] = []
    part["look_first"]["answers"] = []
    assert "neither a find nor named" in _refusal(_contract(part))


def test_receipt_belongs_to_this_part_in_a_good_run() -> None:
    part = _reuse()
    part["look_first"]["found"] = []
    sent, ended = _drive(_contract(part))
    assert ended.outcome is EnumRunOutcome.WORKS
    assert not _models_asked(sent)
    zero = _start(_contract(_new_part("slugs", [])))
    assert zero.state is not None
    assert zero.state.outcome is None
