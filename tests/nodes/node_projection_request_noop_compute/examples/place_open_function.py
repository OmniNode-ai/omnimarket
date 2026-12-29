# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put one open function of a generated frame into a handler file in the tree.

``place_open_function.py <request.json> <frame_output.json> [--apply ROOT | --check ROOT]``

The function's signature, docstring and open body are the frame's own text. The
request names the file, the class it stands before and the names the file must
import. A function of that name already there is replaced. Without a flag the file
is printed as JSON; the same inputs give the same bytes.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from move_typed_to_shared import emit, import_line, read_request
from pydantic import BaseModel, ConfigDict


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Imported(_Strict):
    module: str
    name: str


class Request(_Strict):
    repo_root: str
    target: str
    function: str
    before_class: str
    imports: tuple[Imported, ...]


def open_function(frame: dict[str, object], name: str) -> str:
    entries = frame["files"]
    assert isinstance(entries, list)
    for entry in entries:
        source = str(entry["content"])
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return str(ast.get_source_segment(source, node)) + "\n"
    raise SystemExit(f"refused: the frame holds no function {name}")


def with_import(source: str, wanted: Imported) -> str:
    lines = source.splitlines(keepends=True)
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module == wanted.module:
            names = {alias.name for alias in node.names} | {wanted.name}
            assert node.end_lineno is not None
            lines[node.lineno - 1 : node.end_lineno] = [
                import_line(wanted.module, names) + "\n"
            ]
            return "".join(lines)
    raise SystemExit(f"refused: the file imports nothing from {wanted.module}")


def with_function(source: str, request: Request, function: str) -> str:
    lines = source.splitlines(keepends=True)
    nodes = ast.parse(source).body
    for node in nodes:
        if isinstance(node, ast.FunctionDef) and node.name == request.function:
            assert node.end_lineno is not None
            lines[node.lineno - 1 : node.end_lineno] = [function]
            return "".join(lines)
    anchor = next(
        node
        for node in nodes
        if isinstance(node, ast.ClassDef) and node.name == request.before_class
    )
    lines[anchor.lineno - 1 : anchor.lineno - 1] = [function, "\n\n"]
    return "".join(lines)


def build(request: Request, frame: dict[str, object], base: Path) -> dict[str, str]:
    root = (base / request.repo_root).resolve()
    source = (root / request.target).read_text(encoding="utf-8")
    for wanted in request.imports:
        source = with_import(source, wanted)
    function = open_function(frame, request.function)
    return {request.target: with_function(source, request, function)}


def main(argv: list[str]) -> int:
    request = read_request(Request, argv[0])
    frame = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    return emit(build(request, frame, Path(argv[0]).resolve().parent), argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
