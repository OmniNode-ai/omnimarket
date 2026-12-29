# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The written package is imported and strictly type checked from an empty folder (OMN-28641).

The files are written by the factory's own file writer. Two planted faults must be refused by both the import and
the type check: a relative import of a model that points nowhere, and a model file left out.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.codegen.models import (
    ModelCodegenPipelineState,
    ModelFileWriteCommand,
    ModelGeneratedFile,
)
from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_codegen_file_writer_effect.handlers.handler_codegen_file_writer import (
    HandlerCodegenFileWriter,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)

_EXAMPLES = Path(__file__).parent / "examples"
_ROOT = "frames_under_test"
_KINDS = {
    "locker": ("LockerPrice", "LockerRules", EnumCodeNodeKind.COMPUTE),
    "tray": ("TraySales", "Tray", EnumCodeNodeKind.REDUCER),
}

Files = dict[str, str]


def _frame(example: str) -> ModelNodeFrameComputeResult:
    node_name, protocol, kind = _KINDS[example]
    return HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest(
            node_name=node_name,
            node_kind=kind,
            protocol_name=protocol,
            protocol_source=(_EXAMPLES / f"{example}_protocol.txt").read_text(
                encoding="utf-8"
            ),
            package_root=_ROOT,
        )
    )


def _with_right_bodies(handler_source: str, bodies: str) -> str:
    given = {
        node.name: node.body
        for node in ast.parse(bodies).body
        if isinstance(node, ast.FunctionDef)
    }
    tree = ast.parse(handler_source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in given:
            node.body = given[node.name]
    return ast.unparse(tree) + "\n"


def _write(root: Path, files: Files) -> None:
    spec = ModelCodegenSpec(
        node_name="Written",
        namespace="ns",
        archetype="compute",
        inputs={"a": {"type": "str"}},
        outputs={"b": {"type": "str"}},
        rule="r",
    )
    HandlerCodegenFileWriter().handle(
        ModelFileWriteCommand(
            state=ModelCodegenPipelineState(spec=spec),
            target_root=str(root / _ROOT),
            files=tuple(
                ModelGeneratedFile(relative_path=path, content=content)
                for path, content in files.items()
            ),
        )
    )
    (root / _ROOT / "__init__.py").write_text("", encoding="utf-8")


def _import_and_check(root: Path, module: str) -> tuple[bool, bool]:
    """Whether the package imports and whether strict mypy accepts it, both run in the empty folder."""
    imported = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    checked = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--config-file",
            "/dev/null",
            "--no-incremental",
            "-p",
            _ROOT,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return imported.returncode == 0, checked.returncode == 0


def _files(example: str) -> tuple[ModelNodeFrameComputeResult, Files]:
    result = _frame(example)
    return result, {item.relative_path: item.content for item in result.files}


def _module(result: ModelNodeFrameComputeResult) -> str:
    return f"{_ROOT}.{result.handler_path.removesuffix('.py').replace('/', '.')}"


@pytest.mark.unit
@pytest.mark.parametrize("example", _KINDS)
@pytest.mark.parametrize("body", ["empty", "right"])
def test_emitted_package_imports_and_type_checks_strictly(
    tmp_path: Path, example: str, body: str
) -> None:
    result, files = _files(example)
    if body == "right":
        right = (_EXAMPLES / f"{example}_right.txt").read_text(encoding="utf-8")
        files[result.handler_path] = _with_right_bodies(
            files[result.handler_path], right
        )
    _write(tmp_path, files)
    assert _import_and_check(tmp_path, _module(result)) == (True, True)


def _relative_import(result: ModelNodeFrameComputeResult, files: Files) -> None:
    models = result.models_module.rsplit(".", 1)[1]
    files[result.handler_path] = files[result.handler_path].replace(
        f"from {result.models_module} import", f"from .models.{models} import"
    )


def _no_models_file(result: ModelNodeFrameComputeResult, files: Files) -> None:
    del files[result.models_path]


@pytest.mark.unit
@pytest.mark.parametrize("plant", [_relative_import, _no_models_file])
def test_emitted_package_planted_fault_is_refused_by_both(
    tmp_path: Path,
    plant: Callable[[ModelNodeFrameComputeResult, Files], None],
) -> None:
    result, files = _files("locker")
    plant(result, files)
    _write(tmp_path, files)
    assert _import_and_check(tmp_path, _module(result)) == (False, False)


@pytest.mark.unit
@pytest.mark.parametrize("example", _KINDS)
def test_emitted_package_is_in_the_formatters_form(
    tmp_path: Path, example: str
) -> None:
    _, files = _files(example)
    _write(tmp_path, files)
    for command in (
        ["format", "--check"],
        ["check", "--select=E,F,I,UP,C4", "--ignore=E501"],
    ):
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                *command,
                "--isolated",
                "--no-cache",
                "--target-version=py312",
                _ROOT,
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 0, run.stdout + run.stderr
