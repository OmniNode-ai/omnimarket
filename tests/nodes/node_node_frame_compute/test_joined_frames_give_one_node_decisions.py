# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The written decisions, bindings and handlers of a joined node, and its one decision (OMN-28784)."""

from __future__ import annotations

import ast
import hashlib
import importlib
from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_node_frame_compute.join_support import (
    ANSWERS,
    ENUMS_MODULE,
    HANDLER_MODULES,
    METHODS,
    MODELS,
    MODELS_MODULE,
    NODE,
    NODE_NAMES,
    PACKAGE,
    PROTOCOLS_MODULE,
    ROOT,
    body_of,
    join_declared,
    join_request,
    layout_request,
    statements_of,
    stem,
)
from tests.nodes.node_node_frame_compute.layout_support import (
    files_of,
    formatter_faults,
    import_written,
    lay_out,
    module_names,
    write_tree,
)

# The stored answers as they were taken, pinned apart from the requests.
_PINNED = {
    "plan_water": "a4d766cda57e7cf605c137c26a999cfe5064f37437ee304efd4e36ea8f2312c9",
    "admit_bed": "8a7d121761826298df85f231a98058a0492e73800146ea2f27287ffa3e47741b",
    "apply_plan": "663654dcc48070e122fb0511626f151099140f6faade5a3a86ec488110f0208b",
    "report_bed": "68684dc3c795dc139a2eb70bd55e12482fc50ae51bb8360476cb36b6526c563a",
}
_HANDLERS = tuple(f"{ROOT}/handlers/handler_{stem(name)}.py" for name in NODE_NAMES)


def _joined() -> dict[str, str]:
    result = join_declared(join_request())
    assert result.refusals == ()
    return files_of(result)


def _bindings(source: str) -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module != "__future__":
            found.update(
                (item.asname or item.name, node.module or "", item.name)
                for item in node.names
            )
        elif isinstance(node, ast.Import):
            found.update(
                (item.asname or item.name, "", item.name) for item in node.names
            )
    return found


def _from(module: str, *names: str) -> set[tuple[str, str, str]]:
    return {(name, module, name) for name in names}


def test_joined_frames_give_one_node_with_every_binding_as_requested() -> None:
    files = _joined()
    reason = _from(ENUMS_MODULE, "EnumWaterReason")

    def carried(name: str, *others: str) -> set[tuple[str, str, str]]:
        return _from(
            MODELS_MODULE, f"Model{name}Request", f"Model{name}Result", *others
        )

    expected = [
        reason
        | carried("BedPlanCompute", "ModelBedReading", "ModelBedRule", "ModelBedPlan"),
        reason
        | carried("BedAdmitCompute", "ModelBedReading", "ModelBedAdmission")
        | _from("typing", "cast")
        | {("itertools", "", "itertools")},
        carried("BedApplyCompute", "ModelBedPlan"),
        carried(
            "BedReportCompute",
            "ModelBedReading",
            "ModelBedAdmission",
            "ModelBedNote",
        ),
    ]
    assert [_bindings(files[path]) for path in _HANDLERS] == expected
    assert _bindings(files[MODELS]) == _from("pydantic", "BaseModel", "ConfigDict") | (
        _from(ENUMS_MODULE, "EnumCrop", "EnumWaterReason")
    )


@pytest.mark.parametrize("index", range(4), ids=list(NODE_NAMES))
def test_joined_frames_give_one_node_keeping_each_stored_answer(index: int) -> None:
    method = METHODS[index]
    assert hashlib.sha256(ANSWERS[method].encode()).hexdigest() == _PINNED[method]

    source = _joined()[_HANDLERS[index]]

    assert statements_of(source, method) == statements_of(
        body_of(method, ANSWERS[method]), method
    )


@pytest.mark.parametrize("index", range(4), ids=list(NODE_NAMES))
def test_joined_frames_give_one_node_whose_handle_forwards_each_field(
    index: int,
) -> None:
    method, name = METHODS[index], NODE_NAMES[index]
    tree = ast.parse(_joined()[_HANDLERS[index]])
    handler = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    assert handler.name == f"Handler{name}"
    handle = next(
        node
        for node in handler.body
        if isinstance(node, ast.FunctionDef) and node.name == "handle"
    )
    decision = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == method
    )
    parameters = [argument.arg for argument in decision.args.args]

    assigned, returned = handle.body
    assert isinstance(assigned, ast.Assign)
    assert isinstance(assigned.value, ast.Call)
    assert ast.unparse(assigned.value.func) == method
    assert assigned.value.args == []
    assert {item.arg: ast.unparse(item.value) for item in assigned.value.keywords} == {
        parameter: f"request.{parameter}" for parameter in parameters
    }
    assert isinstance(returned, ast.Return)
    assert isinstance(returned.value, ast.Call)
    assert ast.unparse(returned.value.func) == f"Model{name}Result"
    assert {item.arg: ast.unparse(item.value) for item in returned.value.keywords} == {
        method: ast.unparse(assigned.targets[0])
    }


_CALL = f"""
from {ENUMS_MODULE} import EnumCrop, EnumWaterReason
from {MODELS_MODULE} import *
from {PROTOCOLS_MODULE} import *
import {PACKAGE}.{NODE}.handlers as handlers

reading = ModelBedReading(bed="b1", moisture=10, crop=EnumCrop.KALE)
plan = handlers.HandlerBedPlanCompute().handle(
    ModelBedPlanComputeRequest(reading=reading, rule=ModelBedRule(target=50, cap=30))
).plan_water
assert (plan.litres, plan.reason) == (30, EnumWaterReason.CAPPED)
admit = handlers.HandlerBedAdmitCompute()
taken = admit.handle(
    ModelBedAdmitComputeRequest(reading=reading, open_beds=("b1",))
).admit_bed
assert (taken.admitted, taken.reason) == (False, EnumWaterReason.BUSY)
given = handlers.HandlerBedApplyCompute().handle(
    ModelBedApplyComputeRequest(plan=plan, tank_litres=4)
).apply_plan
assert (given.litres, given.reason) == (4, EnumWaterReason.CAPPED)
note = handlers.HandlerBedReportCompute().handle(
    ModelBedReportComputeRequest(reading=reading, admission=taken)
).report_bed
assert (note.text, note.echo) == ("b1 kale out", EnumWaterReason.BUSY)
assert isinstance(admit, ProtocolBedAdmitter)
assert sorted(handlers.__all__) == handlers.__all__
assert len(handlers.__all__) == 4
"""


def test_joined_frames_give_one_node_that_imports_and_answers(tmp_path: Path) -> None:
    files = _joined()
    write_tree(tmp_path, files)
    modules = module_names(files)

    for order in (modules, modules[::-1], [HANDLER_MODULES[3]], [PROTOCOLS_MODULE]):
        done = import_written(
            tmp_path, [name.removesuffix(".__init__") for name in order], _CALL
        )
        assert done.returncode == 0, done.stderr
    assert formatter_faults(tmp_path, files) == ""


def _handler_module() -> Any:
    return importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_join"
    )


def test_joined_frames_give_one_node_from_parts_that_hold_the_decorators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the join hands to its decision: every class of every member, with its text."""
    module = _handler_module()
    refusal = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute"
    ).ModelFrameRefusal(reason="seen")
    seen: list[tuple[int, str, str, str]] = []

    def record(parts: Any) -> Any:
        seen.extend((p.position, p.path, p.name, p.digest) for p in parts)
        return refusal

    monkeypatch.setattr(module, "join_same_path", record)
    result = join_declared(join_request())

    expected: list[tuple[int, str, str, str]] = []
    for index in range(4):
        layout = layout_request(index)
        written = files_of(lay_out(layout))
        for item in [*layout["types_files"], *layout["protocol_files"]]:
            lines = written[item["path"]].splitlines()
            for node in ast.parse(written[item["path"]]).body:
                if isinstance(node, ast.ClassDef):
                    first = min([node.lineno, *[d.lineno for d in node.decorator_list]])
                    text = "\n".join(lines[first - 1 : node.end_lineno])
                    digest = hashlib.sha256(text.encode()).hexdigest()
                    expected.append((index, item["path"], node.name, digest))
    assert seen == expected
    assert result.refusals == (refusal,)
    assert result.files == ()


def _part(position: int, path: str, name: str, digest: str) -> Any:
    model = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join"
    ).ModelFrameJoinPart
    return model(position=position, path=path, name=name, digest=digest)


def test_joined_frames_give_one_node_owned_by_the_first_member_of_each_class() -> None:
    parts = (
        _part(0, "a.py", "Zed", "1"),
        _part(0, "b.py", "Bee", "2"),
        _part(1, "a.py", "Cee", "3"),
        _part(1, "a.py", "Zed", "1"),
        _part(2, "b.py", "Bee", "2"),
        _part(2, "a.py", "Ant", "4"),
    )

    owners = _handler_module().join_same_path(parts)

    assert [(item.position, item.name) for item in owners] == [
        (0, "Zed"),
        (0, "Bee"),
        (1, "Cee"),
        (2, "Ant"),
    ]
    assert _handler_module().join_same_path(()) == ()
