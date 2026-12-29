# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put a model's untouched answer under a function's signature, or compare them.

``put_body.py <target.py> <function_name> <answer_file> (--apply | --replace | --check)``

--apply fills an open function (its body is ``raise NotImplementedError``). --replace swaps the body of a
finished one. Both keep the signature and docstring, change only the indentation of the answer's statements
and add the answer's top-level imports below the module's own, which the formatter then sorts and merges.
--check compares the parsed statements, so a formatter's changes do not count.
"""

from __future__ import annotations

import ast
import sys
import textwrap
from pathlib import Path


def _body_after_docstring(func: ast.FunctionDef) -> list[ast.stmt]:
    first = func.body[0]
    docstring = (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )
    return list(func.body[1:] if docstring else func.body)


def _find_function(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _code(answer: str) -> str:
    """The first fenced block of the answer, or all of it when it has no fence."""
    lines = answer.splitlines()
    fences = [i for i, line in enumerate(lines) if line.strip().startswith("```")]
    if len(fences) >= 2:
        lines = lines[fences[0] + 1 : fences[1]]
    return textwrap.dedent("\n".join(lines).strip("\n")) + "\n"


def _wanted(answer: str, name: str) -> tuple[list[ast.stmt], list[str], list[str]]:
    """The wanted statements, their source lines indented by four, and the import statements."""
    text = _code(answer)
    tree = ast.parse(text)
    whole = _find_function(tree, name)
    others = [
        node
        for node in tree.body
        if node is not whole and not isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    if whole is None or others:
        raise SystemExit("refused: the answer is not the one function and its imports")
    statements = _body_after_docstring(whole)
    if not statements:
        raise SystemExit("refused: the answer holds no statement")
    lines = text.splitlines()
    start = statements[0].lineno - 1
    while start > whole.lineno and lines[start - 1].strip().startswith("#"):
        start -= 1
    block = "\n".join(lines[start : statements[-1].end_lineno])
    imports = [
        "\n".join(lines[node.lineno - 1 : node.end_lineno])
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
    ]
    return (
        statements,
        textwrap.indent(textwrap.dedent(block), "    ").splitlines(),
        imports,
    )


def _refuse(message: str) -> int:
    sys.stderr.write(f"refused: {message}\n")
    return 2


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[3] not in ("--apply", "--replace", "--check"):
        return _refuse(
            "usage: put_body.py <target.py> <function_name> <answer_file> (--apply | --replace | --check)"
        )
    target, name, mode = Path(argv[0]), argv[1], argv[3]
    text = target.read_text(encoding="utf-8")
    tree = ast.parse(text)
    func = _find_function(tree, name)
    if func is None:
        return _refuse(f"function {name} not found")
    statements = _body_after_docstring(func)
    wanted, lines, imports = _wanted(Path(argv[2]).read_text(encoding="utf-8"), name)
    if mode == "--check":
        if [ast.dump(s) for s in statements] == [ast.dump(s) for s in wanted]:
            return 0
        sys.stderr.write("differs\n")
        return 1
    is_open = [ast.unparse(s) for s in statements] == ["raise NotImplementedError"]
    if (mode == "--apply") is not is_open:
        return _refuse(f"{mode} does not fit the state of {name}")
    out = text.splitlines()
    out[statements[0].lineno - 1 : statements[-1].end_lineno] = lines
    after = max(
        node.end_lineno or node.lineno
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    )
    out[after:after] = imports
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
