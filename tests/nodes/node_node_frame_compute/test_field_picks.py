# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Direct fields of an earlier compute decision, through the frame handler."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameRefusal,
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)
from tests.nodes.node_node_frame_compute.test_frame_from_protocol import (
    _request as _example,
)
from tests.nodes.node_node_frame_compute.test_frame_from_protocol import (
    _sources,
)
from tests.nodes.node_node_frame_compute.test_whole_module_from_answers import (
    _complete,
    _run,
)
from tests.nodes.node_node_frame_compute.test_whole_module_from_answers import (
    _request as _versioned,
)

pytestmark = pytest.mark.unit
_EXAMPLES = Path(__file__).parent / "examples"
_WAIT = (_EXAMPLES / "wait_protocol.txt").read_text(encoding="utf-8")
_SUPPORTED = _WAIT.replace("ceiling: JsonValue", "ceiling: int | None")
_WAIT_PICKS = [
    {
        "decision": "next_step",
        "parameter": "effective_wait",
        "from_step": "effective_wait",
        "field": "seconds",
    },
    {
        "decision": "waited_seconds",
        "parameter": "effective_wait",
        "from_step": "effective_wait",
        "field": "seconds",
    },
    {
        "decision": "said",
        "parameter": "mark",
        "from_step": "effective_wait",
        "field": "mark",
    },
]


def _wait(source: str, **changes: object) -> ModelNodeFrameComputeRequest:
    return ModelNodeFrameComputeRequest.model_validate(
        {
            "node_kind": "compute",
            "node_name": "NodeLabUnitWait",
            "protocol_name": "WaitRules",
            "protocol_source": source,
            **changes,
        }
    )


def _fields(source: str, name: str) -> list[str]:
    model = next(
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.ClassDef) and n.name == name
    )
    return [node.target.id for node in model.body if isinstance(node, ast.AnnAssign)]


@pytest.mark.parametrize(
    "pick", _WAIT_PICKS, ids=["next_step", "waited_seconds", "said"]
)
def test_picked_field_one_occurrence(pick: dict[str, str]) -> None:
    # Isolate each consumer so a refusal in the first cannot mask the other two.
    decision = pick["decision"]
    source = "\n".join(
        line
        for line in _SUPPORTED.splitlines()
        if not line.startswith("    def ")
        or line.startswith(("    def effective_wait(", f"    def {decision}("))
    )
    plain = _run(_wait(source))
    if decision == "said":
        assert plain.refusals == ()
        models, handler = _sources(plain)
        assert "mark" in _fields(models, plain.request_model)
        assert "mark=request.mark," in handler
    else:
        assert plain.refusals == (
            ModelFrameRefusal(
                method=decision,
                parameter="effective_wait",
                reason="takes the result of 'effective_wait', which is ModelLabUnitEffectiveWait",
            ),
        )
    result = _run(_wait(source, picks=[pick]))
    assert result.refusals == ()
    models, handler = _sources(result)
    assert f"{pick['parameter']}=effective_wait_value.{pick['field']}," in handler
    assert pick["parameter"] not in _fields(models, result.request_model)
    assert _fields(models, result.result_model) == [decision]
    assert "effective_wait=effective_wait_value," not in handler


def test_picked_field_eleven_calls() -> None:
    result = _run(_wait(_SUPPORTED, picks=_WAIT_PICKS))
    assert result.refusals == ()
    models, handler = _sources(result)
    assert len(result.decisions) == 11
    assert len(_fields(models, result.request_model)) == 15
    assert _fields(models, result.result_model) == ["answer", "exit_word"]
    # The class at 85f05fbd4e14 contains no annotation of ceiling.
    expected = (_EXAMPLES / "wait_handler.txt").read_bytes()
    assert len(expected) == 2510
    start = handler.index("class HandlerNodeLabUnitWait:")
    assert handler[start : handler.index("\n\ndef ", start)].encode() == expected


def test_picked_field_still_refuses_json_value() -> None:
    result = _run(_wait(_WAIT, picks=_WAIT_PICKS))
    assert result.refusals == (
        ModelFrameRefusal(
            method="effective_wait",
            parameter="ceiling",
            reason="a type the tables do not know",
        ),
    )
    assert result.files == result.complete_files == ()


_PAIR = """\
class Pair(BaseModel):
    left: int
    right: int

class WaitRules(Protocol):
    def pair(self, seed: int) -> Pair: ...
    def total(self, *, amount: int) -> int: ...
"""
_PICK = {
    "decision": "total",
    "parameter": "amount",
    "from_step": "pair",
    "field": "left",
}
_BODIES = [
    {
        "name": "pair",
        "source": "def pair(seed: int) -> Pair:\n    return Pair(left=seed, right=-seed)",
    },
    {"name": "total", "source": "def total(*, amount: int) -> int:\n    return amount"},
]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_picked_field_same_type_in_both_copies() -> None:
    requests = [
        _wait(_PAIR, bodies=_BODIES, picks=[_PICK | {"field": field}])
        for field in ("left", "right")
    ]
    assert len({_digest(r.model_dump_json()) for r in requests}) == 2
    results = []
    for request, field in zip(requests, ("left", "right"), strict=True):
        dumped = request.model_dump_json()
        assert request.model_dump(mode="json")["picks"] == [_PICK | {"field": field}]
        assert ModelNodeFrameComputeRequest.model_validate_json(dumped) == request
        result = _run(request)
        assert result.refusals == ()
        models, handler = _sources(result)
        complete = _complete(result)[result.handler_path]
        for module in (handler, complete):
            assert f"amount=pair_value.{field}," in module
            assert "pair=pair_value," not in module
            assert "request.amount" not in module
        assert _fields(models, result.request_model) == ["seed"]
        assert _fields(models, result.result_model) == ["total"]
        for body in _BODIES:
            assert body["source"] in complete
        results.append(result)
    left, right = results
    assert left.decisions == right.decisions
    assert (
        _sources(left)[1].replace("pair_value.left", "pair_value.right")
        == _sources(right)[1]
    )
    assert (
        _complete(left)[left.handler_path].replace(
            "pair_value.left", "pair_value.right"
        )
        == _complete(right)[right.handler_path]
    )


_TWO = """\
class Pair(BaseModel):
    left: int
    right: int

class Span(BaseModel):
    width: int

class WaitRules(Protocol):
    def pair(self, seed: int) -> Pair: ...
    def span(self, size: int) -> Span: ...
    def total(self, *, amount: int, extra: int) -> int: ...
"""
_TWO_BODIES = [
    _BODIES[0],
    {
        "name": "span",
        "source": "def span(size: int) -> Span:\n    return Span(width=size)",
    },
    {
        "name": "total",
        "source": "def total(*, amount: int, extra: int) -> int:\n    return amount - extra",
    },
]


@pytest.mark.parametrize(
    ("from_step", "field"),
    [("pair", "right"), ("span", "width")],
    ids=["one_step_two_fields", "two_steps"],
)
def test_picked_field_two_parameters_of_one_decision(
    from_step: str, field: str
) -> None:
    second = {
        "decision": "total",
        "parameter": "extra",
        "from_step": from_step,
        "field": field,
    }
    # The list runs against the parameter order: each pick finds its own place.
    request = _wait(_TWO, bodies=_TWO_BODIES, picks=[second, _PICK])
    result = _run(request)
    assert result.refusals == ()
    assert _run(request).model_dump_json() == result.model_dump_json()
    models, handler = _sources(result)
    call = (
        "        total_value = total(\n"
        "            amount=pair_value.left,\n"
        f"            extra={from_step}_value.{field},\n"
        "        )\n"
    )
    for module in (handler, _complete(result)[result.handler_path]):
        assert module.count("total_value = total(") == 1
        assert call in module
    assert _fields(models, result.request_model) == ["seed", "size"]


def test_picked_field_command_reads_the_same_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The child runs outside the checkout and must use the same source as pytest.
    monkeypatch.setenv(
        "PYTHONPATH",
        str(Path(__file__).resolve().parents[3] / "src"),
        prepend=os.pathsep,
    )
    request = _wait(_PAIR, bodies=_BODIES, picks=[_PICK])
    (tmp_path / "request.json").write_text(request.model_dump_json(), encoding="utf-8")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnibase_core.cli.cli_commands",
            "node",
            "node_node_frame_compute",
            "--input",
            "request.json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    state = json.loads((tmp_path / ".onex_state/workflow_result.json").read_bytes())
    result = ModelNodeFrameComputeResult.model_validate(state["terminal_payload"])
    assert result == _run(request)
    assert "amount=pair_value.left," in _complete(result)[result.handler_path]


def test_picked_field_is_a_frozen_closed_record() -> None:
    request = _wait(_PAIR, picks=[_PICK])
    with pytest.raises(ValidationError, match="frozen_instance"):
        request.picks[0].field = "right"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        _wait(_PAIR, picks=[_PICK | {"expression": "left"}])


def test_picked_field_leaves_an_independent_request_occurrence() -> None:
    source = _PAIR + "    def other(self, amount: str) -> str: ...\n"
    result = _run(_wait(source, picks=[_PICK]))
    assert result.refusals == ()
    models, handler = _sources(result)
    assert _fields(models, result.request_model) == ["seed", "amount"]
    assert "amount: str" in models
    assert "amount=pair_value.left," in handler
    assert "amount=request.amount," in handler


def _refused(
    result: ModelNodeFrameComputeResult, pick: dict[str, str], reason: str
) -> None:
    assert result.refusals == (
        ModelFrameRefusal(
            method=pick["decision"],
            parameter=pick["parameter"],
            reason=reason,
        ),
    )
    assert result.files == result.complete_files == ()
    assert result.decisions == ()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        pytest.param({"decision": "missing"}, "unknown pick decision", id="decision"),
        pytest.param(
            {"parameter": "missing"}, "unknown pick parameter", id="parameter"
        ),
        pytest.param({"from_step": "missing"}, "unknown pick step", id="step"),
        pytest.param({"from_step": "total"}, "pick from the same decision", id="self"),
        pytest.param({"field": "missing"}, "unknown pick field", id="field"),
        pytest.param(
            {"field": "left.real"}, "pick needs a direct field name", id="nested"
        ),
        pytest.param(
            {"field": "left[0]"}, "pick needs a direct field name", id="indexed"
        ),
        pytest.param(
            {"field": "left + 1"}, "pick needs a direct field name", id="expression"
        ),
    ],
)
def test_pick_refused_selector(change: dict[str, str], reason: str) -> None:
    pick = _PICK | change
    _refused(_run(_wait(_PAIR, picks=[pick], bodies=_BODIES)), pick, reason)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        pytest.param(
            "-> Pair", "-> int", "pick step does not return a record", id="scalar"
        ),
        pytest.param(
            "-> Pair",
            "-> Pair | None",
            "pick step does not return a record",
            id="optional-record",
        ),
        pytest.param(
            "left: int",
            "left: int | None",
            "pick field and parameter have different types",
            id="nullable",
        ),
        pytest.param(
            "amount: int",
            "amount: int | None",
            "pick field and parameter have different types",
            id="widening",
        ),
        pytest.param(
            "left: int",
            "left: bool",
            "pick field and parameter have different types",
            id="type",
        ),
        pytest.param(
            "left: int",
            "left: int = 0",
            "default on a picked field",
            id="field-default",
        ),
        pytest.param(
            "*, amount: int",
            "amount: int = 0",
            "default on a pick parameter",
            id="default",
        ),
        pytest.param(
            "amount: int",
            "amount: int = 0",
            "default on a pick parameter",
            id="keyword-default",
        ),
        pytest.param(
            "right: int", "left: int", "ambiguous pick field", id="duplicate-field"
        ),
        pytest.param(
            "*, amount: int",
            "amount: int, *, amount: int",
            "ambiguous pick parameter",
            id="duplicate-parameter",
        ),
        pytest.param(
            "    def total",
            "    def amount(self) -> int: ...\n    def total",
            "pick shadows another decision",
            id="collision",
        ),
    ],
)
def test_pick_refused_declaration(old: str, new: str, reason: str) -> None:
    source = _PAIR.replace(old, new)
    assert source != _PAIR
    _refused(_run(_wait(source, picks=[_PICK])), _PICK, reason)


def test_pick_refused_later_step() -> None:
    source = _PAIR + "    def later(self) -> Pair: ...\n"
    pick = _PICK | {"from_step": "later"}
    _refused(_run(_wait(source, picks=[pick])), pick, "pick from a later decision")


@pytest.mark.parametrize("second", ["left", "right"])
def test_pick_refused_duplicate_binding(second: str) -> None:
    picks = [_PICK, _PICK | {"field": second}]
    _refused(_run(_wait(_PAIR, picks=picks)), _PICK, "two picks for one parameter")


@pytest.mark.parametrize("versioned", [False, True])
def test_pick_refused_reducer(versioned: bool) -> None:
    request = _versioned() if versioned else _example("tray")
    assert _run(request).refusals == ()
    picked = ModelNodeFrameComputeRequest.model_validate(
        request.model_dump() | {"picks": [_PICK]}
    )
    _refused(_run(picked), _PICK, "picks require a compute node")


def _legacy(example: str) -> ModelNodeFrameComputeRequest:
    if example == "kept":
        path = (
            _EXAMPLES.parents[1]
            / "node_versions_row_delivery_compute/examples/frame_request.json"
        )
        return ModelNodeFrameComputeRequest.model_validate_json(path.read_bytes())
    if example == "versioned":
        return _versioned()
    if example == "invalid":
        return _example(
            "locker", "class LockerRules(Protocol):\n    def price(self, x) -> int: ..."
        )
    if not example.endswith("_complete"):
        return _example(example)
    name = example.removesuffix("_complete")
    right = (_EXAMPLES / f"{name}_right.txt").read_text(encoding="utf-8")
    bodies = [
        {"name": node.name, "source": ast.get_source_segment(right, node)}
        for node in ast.parse(right).body
        if isinstance(node, ast.FunctionDef)
    ]
    return ModelNodeFrameComputeRequest.model_validate(
        _example(name).model_dump() | {"bodies": bodies}
    )


# SHA-256 of the request and the entire ordered result at the merge base.
_LEGACY = {
    "locker": (
        "8c30e5223b3382f0a89845a72703a67e5a4e4acefba5e437f8a864fd33ff1f03",
        "bec8fc53f81d3d5e4790aea60fcb36a60a36e52ff524c0aaf5c35796197f495d",
    ),
    "tray": (
        "885f3a063974b46d5330738c8602be3adabf62db103d2b851b5697308ac6dfbc",
        "3e5c7c64a4cf798c1c3254688b3c9578b553fd163549ea3be361a0a8c8fb16b0",
    ),
    "kept": (
        "1b39436a9e5d81d365e8b43d92d37640e46091ac7531310c76766516b368fb52",
        "07b3adb1784278893482ec70f7f7dc346dfc6fcdf94d6fab10c264d2a316e6a5",
    ),
    "versioned": (
        "3fce885346c94afb07367145191fce6f022fbb0bf1dbe3abfe571a6ae28e1fe4",
        "dcc4aeaa9edb3be1392a040b28755d1d7e20d29d7b4e9992bdfac2b662d29fc7",
    ),
    "invalid": (
        "ce8ccf1a3bbd04a319c41ead8674dcdfd3d961ca6f700aef4785ffccfeb3a84e",
        "a8163137c8dbcbd6166daff3c98847f5d6cde286de8f84afb107b9d254d87b1d",
    ),
    "locker_complete": (
        "8d3db5827d8791a5e685431583798cbc2f43adb12d7f3c680529b8ec232e0d80",
        "9fd1b52268b57e6d5e2740b78bb2da7a61534c6e3989b0adbbd6a33afc4bcfa2",
    ),
    "tray_complete": (
        "8a4f2e3aff1eb7349b3656c5c24c104649aec6f5350c39fd35b80d2e4f5d391a",
        "893959e45734d3ca588bf7092e990889e45e4c68a4d4758a54eae803d41e4789",
    ),
}


@pytest.mark.parametrize("example", _LEGACY)
def test_without_picks_unchanged(example: str) -> None:
    original = _legacy(example)
    with_empty = ModelNodeFrameComputeRequest.model_validate(
        original.model_dump() | {"picks": []}
    )
    for request in (original, with_empty):
        assert "picks" not in request.model_dump()
        assert "picks" not in request.model_dump(mode="json")
        assert request.model_dump_json() == original.model_dump_json()
        assert (
            _digest(request.model_dump_json()),
            _digest(_run(request).model_dump_json()),
        ) == _LEGACY[example]
