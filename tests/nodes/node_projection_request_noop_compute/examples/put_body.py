# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put a model's untouched answer under an open function's signature, or compare them.

``put_body.py <target.py> <function_name> <answer_file> (--apply | --check)``

Only the indentation changes on --apply. --check compares the parsed statements, so
a formatter's changes do not count.
"""

from __future__ import annotations

import ast
import sys
import textwrap
from pathlib import Path


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_not_implemented_raise(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Raise)
        and node.cause is None
        and isinstance(node.exc, ast.Name)
        and node.exc.id == "NotImplementedError"
    )


def _find_function(tree: ast.Module, function_name: str) -> ast.FunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return node
    return None


def _body_after_docstring(func: ast.FunctionDef) -> list[ast.stmt]:
    body = func.body
    if body and _is_docstring(body[0]):
        return list(body[1:])
    return list(body)


def _filter_fences(text: str) -> str:
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
    return "\n".join(lines).strip("\n") + "\n"


def _wanted(answer: str, function_name: str) -> tuple[list[ast.stmt], list[str]]:
    """The wanted statements and their source lines, indented by four spaces."""
    text = _filter_fences(answer)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        text = textwrap.dedent(text)
        tree = ast.parse(text)
    whole = _find_function(tree, function_name)
    statements = _body_after_docstring(whole) if whole else list(tree.body)
    if not statements:
        raise SystemExit("refused: the answer holds no statement")
    lines = text.splitlines()
    block = "\n".join(lines[statements[0].lineno - 1 : statements[-1].end_lineno])
    return statements, textwrap.indent(textwrap.dedent(block), "    ").splitlines()


def _refuse(message: str) -> int:
    print(f"refused: {message}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[3] not in ("--apply", "--check"):
        print(
            "refused: usage: put_body.py <target.py> <function_name> <answer_file> (--apply | --check)",
            file=sys.stderr,
        )
        return 2
    target_path = Path(argv[0])
    function_name = argv[1]
    answer_path = Path(argv[2])
    mode = argv[3]
    try:
        target_text = target_path.read_text(encoding="utf-8")
        answer_text = answer_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    try:
        tree = ast.parse(target_text)
    except SyntaxError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    func = _find_function(tree, function_name)
    if func is None:
        print(f"refused: function {function_name} not found", file=sys.stderr)
        return 2
    statements = _body_after_docstring(func)
    if mode == "--check":
        wanted, _ = _wanted(answer_text, function_name)
        if [ast.dump(stmt) for stmt in statements] == [
            ast.dump(stmt) for stmt in wanted
        ]:
            return 0
        print("differs", file=sys.stderr)
        return 1
    if len(statements) != 1 or not _is_not_implemented_raise(statements[0]):
        print(
            f"refused: function {function_name} does not hold exactly raise NotImplementedError after its docstring",
            file=sys.stderr,
        )
        return 2
    raise_node = statements[0]
    _, wanted_lines = _wanted(answer_text, function_name)
    target_lines = target_text.splitlines()
    start = raise_node.lineno - 1
    end = (
        raise_node.end_lineno
        if raise_node.end_lineno is not None
        else raise_node.lineno
    )
    new_lines = target_lines[:start] + wanted_lines + target_lines[end:]
    target_path.write_text(
        "\n".join(new_lines)
        + ("\n" if target_text.endswith("\n") or new_lines else ""),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
