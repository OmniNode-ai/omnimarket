# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared layout gives the kept seven files from one kept request (OMN-28771)."""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.nodes.node_node_frame_compute.layout_support import (
    LAMP_PROTOCOL,
    LAMP_TYPES,
    NODE,
    REPO,
    files_of,
    formatter_faults,
    import_written,
    interpreter_env,
    kept_request,
    kept_target,
    lamp_request,
    lay_out,
    lay_out_declared,
    module_names,
    write_tree,
)

_CONTRACT = REPO / "src/omnimarket/nodes/node_node_frame_compute/contract.yaml"
_MODELS = "omnimarket.models.model_projection_request_noop"
_PROTOCOL = "omnimarket.protocols.protocol_projection_request_noop"
_HANDLER = f"omnimarket.nodes.{NODE}.handlers.handler_{NODE[5:]}"


def test_declared_layout_rebuilds_the_files_byte_for_byte() -> None:
    result = lay_out(kept_request())

    assert result.refusals == ()
    written = files_of(result)
    target = kept_target()
    assert len(target) == 7
    assert [item.relative_path for item in result.files] == sorted(target)
    for path, content in target.items():
        assert written[path].encode() == content.encode(), path
    assert result.request_model == "ModelProjectionRequestNoopComputeRequest"
    assert result.result_model == "ModelProjectionRequestNoopComputeResult"
    assert result.handler_path == (
        f"src/omnimarket/nodes/{NODE}/handlers/handler_{NODE[5:]}.py"
    )
    assert [item.name for item in result.decisions] == ["request_noop"]
    assert (result.complete_files, result.models_path, result.models_module) == (
        (),
        "",
        "",
    )


def test_declared_layout_rebuilds_the_files_the_same_on_two_runs() -> None:
    first = lay_out(kept_request())
    other = kept_request()
    other["protocol_files"][0]["docstring"] = "Another request in between."
    lay_out(other)

    assert lay_out(kept_request()).model_dump_json() == first.model_dump_json()
    assert files_of(first) == kept_target()


def test_declared_layout_rebuilds_the_files_the_same_in_fresh_interpreters(
    tmp_path: Path,
) -> None:
    program = (
        "import sys\n"
        "from tests.nodes.node_node_frame_compute.layout_support import kept_request, lay_out\n"
        "sys.stdout.write(lay_out(kept_request()).model_dump_json())\n"
    )
    outputs = set()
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
        outputs.add(done.stdout)
    assert len(outputs) == 1


def test_declared_layout_rebuilds_the_files_whatever_saved_outputs_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_tree(tmp_path, dict.fromkeys(kept_target(), "poisoned\n"))
    monkeypatch.chdir(tmp_path)

    assert files_of(lay_out(kept_request())) == kept_target()


_ARMED: list[bool] = []
_OPENED: list[str] = []


def _record_open(event: str, args: tuple[object, ...]) -> None:
    if _ARMED and event == "open":
        _OPENED.append(str(args[0]))


sys.addaudithook(_record_open)


def test_declared_layout_rebuilds_the_files_without_reading_any_file() -> None:
    request = kept_request()
    lay_out(request)  # imports are done before the watch starts
    _OPENED.clear()
    _ARMED.append(True)
    try:
        result = lay_out(request)
    finally:
        _ARMED.clear()

    assert result.refusals == ()
    assert _OPENED == []


def _each_declared_text() -> list[tuple[str, tuple[Any, ...], str]]:
    """Every declared value, the keys that reach it and the one file it is written in."""
    node = f"src/omnimarket/nodes/{NODE}"
    models = "src/omnimarket/models/model_projection_request_noop.py"
    protocol = "src/omnimarket/protocols/protocol_projection_request_noop.py"
    contract = f"{node}/contract.yaml"
    metadata = f"{node}/metadata.yaml"
    cases: list[tuple[str, tuple[Any, ...], str]] = [
        ("types docstring", ("types_files", 0, "docstring"), models),
        ("protocol docstring", ("protocol_files", 0, "docstring"), protocol),
        ("class docstring", ("protocol_files", 0, "class_docstring"), protocol),
    ]
    documents = kept_request()["documents"]
    for block, path in (("contract", contract), ("metadata", metadata)):

        def walk(value: Any, keys: tuple[Any, ...], file: str) -> None:
            if isinstance(value, dict):
                for key, inner in value.items():
                    walk(inner, (*keys, key), file)
            elif isinstance(value, str):
                cases.append((".".join(map(str, keys[1:])), keys, file))

        walk(documents[block], ("documents", block), path)
    return cases


@pytest.mark.parametrize(
    ("label", "keys", "path"),
    _each_declared_text(),
    ids=[case[0] for case in _each_declared_text()],
)
def test_declared_layout_rebuilds_the_files_from_each_declared_value(
    label: str, keys: tuple[Any, ...], path: str
) -> None:
    request = kept_request()
    holder: Any = request
    for key in keys[:-1]:
        holder = holder[key]
    holder[keys[-1]] = "changed value"

    written = files_of(lay_out(request))
    target = kept_target()

    assert sorted(written) == sorted(target), label
    assert [name for name in target if written[name] != target[name]] == [path], label


def test_declared_layout_rebuilds_the_files_that_import_in_either_order(
    tmp_path: Path,
) -> None:
    files = files_of(lay_out(kept_request()))
    assert sorted(files) == sorted(kept_target())
    write_tree(tmp_path, files)
    modules = module_names(files)
    call = f"""
import omnimarket.enums.enum_projection_noop_reason as reasons
from {_MODELS} import ModelProjectionRequestNoopComputeRequest as Request, ModelRequestNoopFacts as Facts
from {_PROTOCOL} import ProtocolProjectionRequestNoop
from {_HANDLER} import HandlerProjectionRequestNoopCompute as Handler
facts = Facts(is_request=True, projected=False, has_tenant=True, has_run_id=True, has_prompt=True, held=True)
assert isinstance(Handler(), ProtocolProjectionRequestNoop)
answer = Handler().handle(Request(facts=facts)).request_noop
assert answer.model_dump(by_alias=True) == {{reasons.NOOP_REASON_KEY: reasons.EnumProjectionNoopReason.SKIPPED}}
"""

    for order in (modules, modules[::-1], [_HANDLER], [_PROTOCOL], [_MODELS]):
        done = import_written(tmp_path, order, call)
        assert done.returncode == 0, done.stderr
    assert formatter_faults(tmp_path, files) == ""


def test_declared_layout_rebuilds_the_files_and_parses_both_documents() -> None:
    files = files_of(lay_out(kept_request()))
    node = f"src/omnimarket/nodes/{NODE}"

    contract = yaml.safe_load(files[f"{node}/contract.yaml"])
    assert contract["handler"]["input_model"] == (
        f"{_MODELS}.ModelProjectionRequestNoopComputeRequest"
    )
    metadata = yaml.safe_load(files[f"{node}/metadata.yaml"])
    assert metadata["entry_points"]["onex.nodes"] == {NODE: f"omnimarket.nodes.{NODE}"}


def test_declared_layout_rebuilds_the_files_through_the_declared_binding() -> None:
    declared = yaml.safe_load(_CONTRACT.read_text("utf-8"))["in_process_handlers"]
    assert declared == {
        "frame_layout": {
            "handler": {
                "module": "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_layout",
                "class": "HandlerNodeFrameLayout",
            }
        },
        "frame_join": {
            "handler": {
                "module": "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_join",
                "class": "HandlerNodeFrameJoin",
            }
        },
        "frame_swift": {
            "handler": {
                "module": "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_swift",
                "class": "HandlerNodeFrameSwift",
            }
        },
        "frame_swift_protocol": {
            "handler": {
                "module": "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_swift_protocol",
                "class": "HandlerNodeFrameSwiftProtocol",
            }
        },
    }
    binding = declared["frame_layout"]["handler"]
    handler = getattr(importlib.import_module(binding["module"]), binding["class"])()
    protocol = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_layout"
    ).ProtocolFrameLayout

    assert isinstance(handler, protocol)
    bound = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.container.container_frame_layout"
    ).FRAME_LAYOUT
    assert isinstance(bound, type(handler))
    assert files_of(lay_out(kept_request())) == kept_target()


@pytest.mark.parametrize(
    "first", ["handler_node_frame_layout", "handler_node_frame_compute"]
)
def test_declared_layout_rebuilds_the_files_when_either_handler_is_imported_first(
    first: str, tmp_path: Path
) -> None:
    second = (
        {"handler_node_frame_layout", "handler_node_frame_compute"} - {first}
    ).pop()
    program = (
        "import importlib, json, sys\n"
        "base = 'omnimarket.nodes.node_node_frame_compute'\n"
        f"importlib.import_module(base + '.handlers.{first}')\n"
        f"importlib.import_module(base + '.handlers.{second}')\n"
        "layout = importlib.import_module(base + '.handlers.handler_node_frame_layout')\n"
        "model = importlib.import_module(base + '.models.model_node_frame_layout')\n"
        "request = model.ModelNodeFrameLayoutRequest.model_validate_json(sys.stdin.read())\n"
        "print(len(layout.HandlerNodeFrameLayout().handle(request).files))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program],
        input=json.dumps(kept_request()),
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=interpreter_env(),
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "7"


def test_declared_layout_rebuilds_the_files_keeping_the_default_of_an_aliased_field() -> (
    None
):
    result = lay_out_declared(lamp_request())

    assert result.refusals == ()
    written = files_of(result)[LAMP_TYPES]
    assert '    shade: str = Field("amber", serialization_alias=SHADE_KEY)\n' in written


def test_declared_layout_rebuilds_the_files_with_an_enum_value_unchanged() -> None:
    value = 'dim "low" \\new é\n\u2028\x0c end'
    request = lamp_request()
    source = request["frame"]["protocol_source"]
    request["frame"]["protocol_source"] = source.replace('"calm"', repr(value))

    result = lay_out_declared(request)

    assert result.refusals == ()
    enum = next(
        node
        for node in ast.parse(files_of(result)[LAMP_TYPES]).body
        if isinstance(node, ast.ClassDef) and node.name == "EnumLampMood"
    )
    assert [
        ast.literal_eval(s.value) for s in enum.body if isinstance(s, ast.Assign)
    ] == [value]


@pytest.mark.parametrize(
    ("declared", "decorators"), [(True, ["runtime_checkable"]), (False, [])]
)
def test_declared_layout_rebuilds_the_files_with_the_declared_decorator(
    declared: bool, decorators: list[str]
) -> None:
    request = lamp_request()
    request["protocol_files"][0]["runtime_checkable"] = declared

    result = lay_out_declared(request)

    assert result.refusals == ()
    protocol = next(
        node
        for node in ast.parse(files_of(result)[LAMP_PROTOCOL]).body
        if isinstance(node, ast.ClassDef)
    )
    assert [ast.unparse(item) for item in protocol.decorator_list] == decorators
