# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A program writes a compute and a reducer frame from one protocol (OMN-28641 AC1).

The two examples beside this file were written by hand before the program: each has a protocol, the models, the
handler with decisions that have no body, and a right and a wrong body. The written frame must equal the hand
one as syntax trees and behave as it does.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.handlers import (
    handler_node_frame_compute as frame_module,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)

_EXAMPLES = Path(__file__).parent / "examples"
_KINDS = {
    "locker": ("LockerPrice", "LockerRules", EnumCodeNodeKind.COMPUTE),
    "tray": ("TraySales", "Tray", EnumCodeNodeKind.REDUCER),
}


def _text(name: str) -> str:
    return (_EXAMPLES / f"{name}.txt").read_text(encoding="utf-8")


def _request(example: str, source: str | None = None) -> ModelNodeFrameComputeRequest:
    node_name, protocol, kind = _KINDS[example]
    return ModelNodeFrameComputeRequest(
        node_name=node_name,
        node_kind=kind,
        protocol_name=protocol,
        protocol_source=source or _text(f"{example}_protocol"),
    )


def _frame(example: str, source: str | None = None) -> ModelNodeFrameComputeResult:
    return frame_module.HandlerNodeFrameCompute().handle(_request(example, source))


def _sources(result: ModelNodeFrameComputeResult) -> tuple[str, str]:
    files = {item.relative_path: item.content for item in result.files}
    return files[result.models_path], files[result.handler_path]


def _shape(source: str) -> str:
    """The syntax tree of a module without its module docstring."""
    body = ast.parse(source).body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    return ast.dump(ast.Module(body=body, type_ignores=[]))


def _complete(handler_source: str, bodies: str) -> str:
    """The handler module with each decision's body taken from ``bodies``."""
    given = {
        node.name: node.body
        for node in ast.parse(bodies).body
        if isinstance(node, ast.FunctionDef)
    }
    tree = ast.parse(handler_source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in given:
            node.body = given[node.name]
    return ast.unparse(tree)


def _run(example: str, bodies: str, request: dict[str, object]) -> object:
    """Load the hand or written modules in memory and call the handler once."""
    result = _frame(example)
    models_source, handler_source = _sources(result)
    models = types.ModuleType(result.models_module)
    sys.modules[result.models_module] = models
    try:
        exec(compile(models_source, "models", "exec"), models.__dict__)
        namespace: dict[str, object] = {"__name__": "written_handler"}
        completed = _complete(handler_source, bodies)
        exec(compile(completed, "handler", "exec"), namespace)
        handler = namespace[f"Handler{_KINDS[example][0]}"]()  # type_of: the node
        request_model = models.__dict__[result.request_model]
        return handler.handle(request_model.model_validate(request)).model_dump()
    finally:
        del sys.modules[result.models_module]


_PARCEL = {"weight_grams": 2001, "longest_cm": 40, "fragile": True}


@pytest.mark.unit
@pytest.mark.parametrize("example", _KINDS)
def test_frame_from_protocol_equals_the_hand_written_example(example: str) -> None:
    result = _frame(example)
    assert result.refusals == ()
    models_source, handler_source = _sources(result)
    assert _shape(models_source) == _shape(_text(f"{example}_models"))
    assert _shape(handler_source) == _shape(_text(f"{example}_handler"))


@pytest.mark.unit
def test_frame_from_protocol_compute_runs_the_right_body_and_not_the_wrong() -> None:
    request: dict[str, object] = {"parcel": _PARCEL}
    right = _run("locker", _text("locker_right"), request)
    assert right == {"price_cents": 300 + 100 + 50}
    assert _run("locker", _text("locker_wrong"), request) != right


@pytest.mark.unit
def test_frame_from_protocol_reducer_runs_the_right_body_and_not_the_wrong() -> None:
    request: dict[str, object] = {
        "state": {"stock": 1},
        "event": {"kind": "sell", "amount": 2},
    }
    right = _run("tray", _text("tray_right"), request)
    assert right == {
        "state": {"stock": 1, "sold": 0},
        "refused": True,
        "note": "not enough stock",
    }
    assert _run("tray", _text("tray_wrong"), request) != right


@pytest.mark.unit
def test_frame_from_protocol_reducer_handler_keeps_nothing_between_calls() -> None:
    result = _frame("tray")
    models_source, handler_source = _sources(result)
    models = types.ModuleType(result.models_module)
    sys.modules[result.models_module] = models
    try:
        exec(compile(models_source, "models", "exec"), models.__dict__)
        namespace: dict[str, object] = {"__name__": "written_reducer"}
        completed = _complete(handler_source, _text("tray_right"))
        exec(compile(completed, "handler", "exec"), namespace)
        handler = namespace["HandlerTraySales"]()
        request_model = models.__dict__[result.request_model]
        first = request_model.model_validate(
            {"state": {"stock": 5}, "event": {"kind": "sell", "amount": 2}}
        )
        other = request_model.model_validate(
            {"state": {"stock": 9}, "event": {"kind": "fill", "amount": 1}}
        )
        before = handler.handle(first)
        assert handler.handle(other).state.stock == 10
        assert handler.handle(first) == before
        assert vars(handler) == {}
    finally:
        del sys.modules[result.models_module]


@pytest.mark.unit
@pytest.mark.parametrize("example", _KINDS)
def test_frame_from_protocol_gives_the_same_bytes_in_every_process(
    example: str,
) -> None:
    program = (
        "import sys\n"
        "from omnimarket.nodes.node_node_frame_compute.handlers."
        "handler_node_frame_compute import HandlerNodeFrameCompute\n"
        "from omnimarket.nodes.node_node_frame_compute.models."
        "model_node_frame_compute import ModelNodeFrameComputeRequest\n"
        "request = ModelNodeFrameComputeRequest.model_validate_json(sys.stdin.read())\n"
        "sys.stdout.write(HandlerNodeFrameCompute().handle(request).model_dump_json())\n"
    )
    written = [
        subprocess.run(
            [sys.executable, "-c", program],
            input=_request(example).model_dump_json(),
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        ).stdout
        for seed in ("1", "2", "3")
    ]
    assert written[0] == written[1] == written[2]
    assert written[0] == _frame(example).model_dump_json()


@pytest.mark.unit
def test_frame_from_protocol_a_changed_type_changes_exactly_its_lines() -> None:
    before = _sources(_frame("locker"))
    source = _text("locker_protocol").replace(
        "small_limit_cm: int = 40", "small_limit_cm: float = 40"
    )
    after = _sources(_frame("locker", source))
    changed = [
        sorted(set(new.splitlines()) - set(old.splitlines()))
        for old, new in zip(before, after, strict=True)
    ]
    assert changed == [
        ["    small_limit_cm: float = 40"],
        ["    small_limit_cm: float,"],
    ]


@pytest.mark.unit
def test_frame_from_protocol_imports_records_by_absolute_path() -> None:
    _, handler_source = _sources(_frame("locker"))
    imports = [
        node
        for node in ast.parse(handler_source).body
        if isinstance(node, ast.ImportFrom)
    ]
    assert [(node.level, node.module) for node in imports] == [
        (0, "__future__"),
        (0, "omnimarket.nodes.node_locker_price.models.model_locker_price"),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("example", "result_model"),
    [("locker", "ModelLockerPriceResult"), ("tray", "TrayStep")],
)
def test_frame_from_protocol_names_the_result_model(
    example: str, result_model: str
) -> None:
    result = _frame(example)
    assert result.result_model == result_model
    assert result.request_model == f"Model{_KINDS[example][0]}Request"


@pytest.mark.unit
def test_frame_from_protocol_contract_names_the_published_topic() -> None:
    node = Path(frame_module.__file__).parents[1]
    contract = yaml.safe_load((node / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.node-frame-written.v1"
    ]
    assert contract["terminal_event"] == "onex.evt.omnimarket.node-frame-written.v1"
