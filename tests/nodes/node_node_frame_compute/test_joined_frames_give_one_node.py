# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An ordered list of layout requests gives one node (OMN-28784)."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.nodes.node_node_frame_compute.join_support import (
    DOCSTRINGS,
    ENUMS,
    HANDLER_MODULES,
    METHODS,
    MODELS,
    MODELS_MODULE,
    NODE,
    NODE_NAMES,
    OPERATIONS,
    PACKAGE,
    PRIMARY,
    PROTOCOLS,
    ROOT,
    TICKET,
    TIMEOUT_MS,
    join_declared,
    join_request,
    layout_request,
    member,
    stem,
)
from tests.nodes.node_node_frame_compute.layout_support import (
    files_of,
    interpreter_env,
    kept_request,
    kept_target,
    lamp_request,
    lay_out,
)

_HANDLERS = tuple(f"{ROOT}/handlers/handler_{stem(name)}.py" for name in NODE_NAMES)
_PATHS = sorted(
    (
        ENUMS,
        MODELS,
        PROTOCOLS,
        f"{ROOT}/__init__.py",
        f"{ROOT}/handlers/__init__.py",
        f"{ROOT}/contract.yaml",
        f"{ROOT}/metadata.yaml",
        *_HANDLERS,
    )
)


def _joined() -> dict[str, str]:
    result = join_declared(join_request())
    assert result.refusals == ()
    return files_of(result)


def test_joined_frames_give_one_node_at_exactly_these_paths() -> None:
    result = join_declared(join_request())

    assert result.refusals == ()
    assert [item.relative_path for item in result.files] == _PATHS
    assert result.handler_path == _HANDLERS[PRIMARY]
    assert result.request_model == "ModelBedAdmitComputeRequest"
    assert result.result_model == "ModelBedAdmitComputeResult"
    assert [item.name for item in result.decisions] == list(METHODS)
    assert (result.complete_files, result.models_path, result.models_module) == (
        (),
        "",
        "",
    )


def test_joined_frames_give_one_node_with_each_shared_class_once() -> None:
    files = _joined()

    def classes(path: str) -> list[str]:
        return [
            node.name
            for node in ast.parse(files[path]).body
            if isinstance(node, ast.ClassDef)
        ]

    assert classes(ENUMS) == ["EnumCrop", "EnumWaterReason"]
    assert classes(MODELS) == [
        "ModelBedReading",
        "ModelBedRule",
        "ModelBedPlan",
        "ModelBedPlanComputeRequest",
        "ModelBedPlanComputeResult",
        "ModelBedAdmission",
        "ModelBedAdmitComputeRequest",
        "ModelBedAdmitComputeResult",
        "ModelBedApplyComputeRequest",
        "ModelBedApplyComputeResult",
        "ModelBedNote",
        "ModelBedReportComputeRequest",
        "ModelBedReportComputeResult",
    ]
    assert classes(PROTOCOLS) == [
        "ProtocolBedPlanner",
        "ProtocolBedAdmitter",
        "ProtocolBedApplier",
        "ProtocolBedReporter",
    ]
    assert files[PROTOCOLS].count("@runtime_checkable\nclass ") == 4
    values = {
        node.name: [
            statement.value.value
            for statement in node.body
            if isinstance(statement, ast.Assign)
            and isinstance(statement.value, ast.Constant)
        ]
        for node in ast.parse(files[ENUMS]).body
        if isinstance(node, ast.ClassDef)
    }
    assert values == {
        "EnumCrop": ["kale", "bean"],
        "EnumWaterReason": ["dry", "capped", "busy"],
    }
    for path, docstring in DOCSTRINGS.items():
        assert ast.get_docstring(ast.parse(files[path])) == docstring


def test_joined_frames_give_one_node_with_the_same_bytes_on_two_runs(
    tmp_path: Path,
) -> None:
    first = join_declared(join_request())
    assert first.refusals == ()
    assert join_declared(join_request()).model_dump_json() == first.model_dump_json()

    program = (
        "import sys\n"
        "from tests.nodes.node_node_frame_compute.join_support import "
        "join_declared, join_request\n"
        "sys.stdout.write(join_declared(join_request()).model_dump_json())\n"
    )
    for seed in ("1", "2", "3"):
        done = subprocess.run(
            [sys.executable, "-c", program],
            capture_output=True,
            text=True,
            check=False,
            cwd=tmp_path,
            env=interpreter_env(PYTHONHASHSEED=seed),
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout == first.model_dump_json()


def _alone(layout: dict[str, Any]) -> dict[str, Any]:
    """The join of one member for the same destination and document facts."""
    frame = layout["frame"]
    documents = layout["documents"]
    operation = "only"
    if documents is not None:
        contract = dict(documents["contract"])
        operation = contract.pop("operation")
        name = f"node_{stem(frame['node_name'])}"
        contract.update(contract_name=name, node_name=name, runtime_profiles=None)
        documents = {
            **documents,
            "contract": contract,
            "metadata_header": documents["header"],
            "timeout_ms": None,
            "ticket": None,
            "key_orders": [],
        }
    return {
        "node_name": frame["node_name"],
        "package_root": frame.get("package_root", PACKAGE),
        "node_kind": frame["node_kind"],
        "members": [
            {
                "operation": operation,
                "primary": True,
                "layout": {**layout, "documents": None},
            }
        ],
        "docstrings": [
            {"path": item["path"], "docstring": item["docstring"]}
            for item in [*layout["types_files"], *layout["protocol_files"]]
        ],
        "documents": documents,
        "bare_protocol_classes": [],
        "decisions_with_protocol_docstring": [],
        "one_name_per_line_imports": [],
    }


@pytest.mark.parametrize(
    "layout",
    [
        kept_request(),
        lamp_request(),
        *[layout_request(index) for index in range(3)],
        layout_request(3, existing=[]),
    ],
    ids=["kept", "lamp", *NODE_NAMES],
)
def test_joined_frames_give_one_node_of_one_member_as_the_layout_program_does(
    layout: dict[str, Any],
) -> None:
    expected = lay_out(layout)
    assert expected.refusals == ()

    result = join_declared(_alone(layout))

    assert result.refusals == ()
    assert files_of(result) == files_of(expected)
    assert result.model_dump_json() == expected.model_dump_json()


def test_joined_frames_give_one_node_equal_to_the_kept_files() -> None:
    result = join_declared(_alone(kept_request()))

    assert result.refusals == ()
    assert files_of(result) == kept_target()


def test_joined_frames_give_one_node_with_each_operation_routed() -> None:
    contract = yaml.safe_load(_joined()[f"{ROOT}/contract.yaml"])
    routed = [
        (
            item["operation"],
            item["handler"]["module"],
            item["handler"]["name"],
            item["input_model"],
            item["output_model"],
        )
        for item in contract["handler_routing"]["handlers"]
    ]

    assert routed == [
        (
            operation,
            module,
            f"Handler{name}",
            f"{MODELS_MODULE}.Model{name}Request",
            f"{MODELS_MODULE}.Model{name}Result",
        )
        for operation, module, name in zip(
            OPERATIONS, HANDLER_MODULES, NODE_NAMES, strict=True
        )
    ]
    assert contract["handler_routing"]["default_handler"] == (
        f"{HANDLER_MODULES[PRIMARY]}:HandlerBedAdmitCompute"
    )
    assert contract["name"] == NODE


def test_joined_frames_give_one_node_whose_top_level_names_the_primary() -> None:
    contract = yaml.safe_load(_joined()[f"{ROOT}/contract.yaml"])
    request = f"{MODELS_MODULE}.ModelBedAdmitComputeRequest"
    result = f"{MODELS_MODULE}.ModelBedAdmitComputeResult"

    assert contract["handler"] == {
        "module": HANDLER_MODULES[PRIMARY],
        "class": "HandlerBedAdmitCompute",
        "input_model": request,
        "output_model": result,
    }
    for key, name in (("input_model", request), ("output_model", result)):
        assert f"{contract[key]['module']}.{contract[key]['name']}" == name
    assert contract["runtime_dispatch"]["on_demand"]["command"] == (
        f"uv run python -m {HANDLER_MODULES[PRIMARY]} --handler HandlerBedAdmitCompute"
    )


def test_joined_frames_give_one_node_with_timeout_ticket_and_entry_point() -> None:
    files = _joined()
    contract = yaml.safe_load(files[f"{ROOT}/contract.yaml"])
    metadata = yaml.safe_load(files[f"{ROOT}/metadata.yaml"])

    assert contract["descriptor"]["timeout_ms"] == TIMEOUT_MS
    assert contract["metadata"]["ticket"] == TICKET
    assert metadata["name"] == NODE
    assert metadata["entry_points"] == {"onex.nodes": {NODE: f"{PACKAGE}.{NODE}"}}


def test_joined_frames_give_one_node_in_the_order_of_the_members() -> None:
    request = join_request()
    request["members"] = [member(index) for index in (3, 1, 2, 0)]

    result = join_declared(request)

    assert result.refusals == ()
    contract = yaml.safe_load(files_of(result)[f"{ROOT}/contract.yaml"])
    assert [item["operation"] for item in contract["handler_routing"]["handlers"]] == [
        OPERATIONS[index] for index in (3, 1, 2, 0)
    ]
    assert [item.name for item in result.decisions] == [
        METHODS[index] for index in (3, 1, 2, 0)
    ]
    assert contract["handler"]["class"] == "HandlerBedAdmitCompute"


_MODULE_OF_REFERENCE = "omnimarket.lamp"
_REFERENCES = (
    f"{_MODULE_OF_REFERENCE}:PluginRegistersTheBed",
    f"{_MODULE_OF_REFERENCE}:_register_the_bed_container",
    f"{_MODULE_OF_REFERENCE}:registerTheBed2",
)


def _assert_same_files(written: list[dict[str, str]]) -> None:
    first = written[0]
    for reference, files in zip(_REFERENCES, written, strict=True):
        assert sorted(files) == sorted(first)
        for path, content in files.items():
            assert content == first[path], path
            assert reference not in content, path
            assert reference.partition(":")[2] not in content, path


def test_a_function_reference_writes_the_layout_a_class_reference_writes() -> None:
    written = []
    for reference in _REFERENCES:
        request = kept_request()
        request["adapter_reference"] = reference
        result = lay_out(request)
        assert result.refusals == ()
        written.append(files_of(result))

    assert written[0]
    _assert_same_files(written)


def test_a_function_reference_writes_the_join_a_class_reference_writes() -> None:
    written = []
    for reference in _REFERENCES:
        request = join_request()
        for item in request["members"]:
            item["layout"]["adapter_reference"] = reference
        result = join_declared(request)
        assert result.refusals == ()
        written.append(files_of(result))

    assert written[0]
    _assert_same_files(written)


def test_a_bare_protocol_class_writes_none_of_its_placeholder_docstring() -> None:
    bare = join_request()["members"][0]["layout"]["protocol_files"][0]["name"]
    other = join_request()["members"][1]["layout"]["protocol_files"][0]["name"]
    written = []
    for placeholder in ("Placeholder of the first request.", "Another placeholder."):
        request = join_request()
        request["bare_protocol_classes"] = [bare]
        request["members"][0]["layout"]["protocol_files"][0]["class_docstring"] = (
            placeholder
        )
        request["members"][1]["layout"]["protocol_files"][0]["class_docstring"] = (
            "The docstring of a class that is not bare."
        )
        result = join_declared(request)
        assert result.refusals == ()
        written.append(files_of(result))

    assert written[0] == written[1]
    classes = {
        node.name: ast.get_docstring(node)
        for node in ast.walk(ast.parse(written[0][PROTOCOLS]))
        if isinstance(node, ast.ClassDef)
    }
    assert classes[bare] is None
    assert classes[other] == "The docstring of a class that is not bare."
