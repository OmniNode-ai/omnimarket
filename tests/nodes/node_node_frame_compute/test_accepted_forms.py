# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every accepted protocol form reads back through the written package (OMN-28641)."""

from __future__ import annotations

import subprocess
import sys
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

_ROOT = "frames_under_test"

Files = dict[str, str]

_TABLE: tuple[tuple[str, str | None], ...] = (
    ("int", "7"),
    ("int", "-3"),
    ("float", "1.5"),
    ("float", "-0.0"),
    ("str", repr("\U0001f525")),
    ("str", repr('say "x"')),
    ("str", repr("a\nb")),
    ("str", repr("\x00")),
    ("bool", "True"),
    ("int | None", "None"),
    ("int | None", "4"),
    ("str | None", "None"),
    ("str | None", repr("\U0001f525")),
    ("Colour | None", "None"),
    ("Row | None", "None"),
    ("datetime | None", "None"),
    ("int", None),
    ("float", None),
    ("str", None),
    ("bool", None),
    ("datetime", None),
    ("Colour", None),
    ("Row", None),
    ("list[int]", None),
    ("list[str]", None),
    ("tuple[str, ...]", None),
    ("frozenset[int]", None),
    ("tuple[Colour, ...]", None),
    ("frozenset[str]", None),
    ("None", None),
)

_COLOUR_VALUES = (
    "plain",
    "\U0001f525",
    'say "x"',
    "back\\slash",
    "c:\\new",
    "a\nb\tc",
    "\x00\x7f\u2028",
    "e\u0301",
)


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


def _module(result: ModelNodeFrameComputeResult) -> str:
    return f"{_ROOT}.{result.handler_path.removesuffix('.py').replace('/', '.')}"


def _models_module(result: ModelNodeFrameComputeResult) -> str:
    value = str(result.models_module)
    if value.startswith(_ROOT + "."):
        return value.removesuffix(".py")
    return f"{_ROOT}.{value.removesuffix('.py').replace('/', '.')}"


def _protocol_source() -> str:
    lines = [
        "from __future__ import annotations",
        "from datetime import datetime",
        "from enum import StrEnum",
        "from typing import Protocol",
        "from pydantic import BaseModel",
        "",
        "class Colour(StrEnum):",
    ]
    for index, value in enumerate(_COLOUR_VALUES):
        lines.append(f"    C{index} = {value!r}")
    lines.extend(["", "class Row(BaseModel):"])
    row_index = 0
    for annotation, default in _TABLE:
        if default is not None and "Row" not in annotation:
            lines.append(f"    r{row_index}: {annotation} = {default}")
            row_index += 1
    lines.append("    n: int")
    lines.extend(["", "class Rules(Protocol):"])
    method_index = 0
    for annotation, default in _TABLE:
        for keyword_only in (False, True):
            star = "*, " if keyword_only else ""
            suffix = f" = {default}" if default is not None else ""
            lines.append(
                f"    def m{method_index}(self, {star}p{method_index}: {annotation}{suffix}) -> int: ..."
            )
            method_index += 1
    return "\n".join(lines) + "\n"


@pytest.mark.unit
def test_frame_from_protocol_every_accepted_form_reads_back(tmp_path: Path) -> None:
    source = _protocol_source()
    result = HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest(
            node_name="Forms",
            node_kind=EnumCodeNodeKind.COMPUTE,
            protocol_name="Rules",
            protocol_source=source,
            package_root=_ROOT,
        )
    )
    assert result.refusals == ()
    _write(
        tmp_path,
        {item.relative_path: item.content for item in result.files},
    )
    (tmp_path / "protocol_source.py").write_text(source, encoding="utf-8")

    program = (
        "import inspect, re\n"
        "from pydantic_core import PydanticUndefined\n"
        "import protocol_source as p\n"
        f"import {_models_module(result)} as m\n"
        f"import {_module(result)} as h\n"
        "def _strip(text):\n"
        "    return re.sub(r'[A-Za-z_]+(\\.[A-Za-z_]+)*\\.(?=[A-Z])', '', text).replace(\"<class 'NoneType'>\", 'None')\n"
        "assert [member.name for member in p.Colour] == [member.name for member in m.Colour]\n"
        "for member in p.Colour:\n"
        "    assert m.Colour[member.name].value == member.value\n"
        "for name in p.Row.model_fields:\n"
        "    assert m.Row.model_fields[name].default == p.Row.model_fields[name].default\n"
        "    assert _strip(str(m.Row.model_fields[name].annotation)) == _strip(str(p.Row.model_fields[name].annotation))\n"
        "for name in dir(p.Rules):\n"
        "    if not (name.startswith('m') and name[1:].isdigit()):\n"
        "        continue\n"
        "    for param_name, param in inspect.signature(getattr(p.Rules, name), eval_str=True).parameters.items():\n"
        "        if param_name == 'self':\n"
        "            continue\n"
        "        field = m.ModelFormsRequest.model_fields[param_name]\n"
        "        expected = PydanticUndefined if param.default is inspect.Parameter.empty else param.default\n"
        "        assert field.default == expected, (name, param_name, field.default, expected)\n"
        "        assert _strip(repr(field.annotation)) == _strip(repr(param.annotation)), (name, param_name)\n"
        "        assert inspect.signature(getattr(h, name)).parameters[param_name].kind == param.kind\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", program],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
