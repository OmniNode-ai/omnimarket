# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether one failed test run is the named assert found false (OMN-28559)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple


class FailureFacts(NamedTuple):
    """What the run recorded about the exception that failed one test case."""

    error_type: str
    path: str
    line: int


def judge_failure(
    facts: FailureFacts | None, test_file: Path, test_name: str, marker: str
) -> str:
    """``caught``, a reason it is not caught, or ``not judged: <reason>``."""
    if facts is None:
        return "not judged: the run recorded no failure facts"
    if facts.error_type in ("ImportError", "ModuleNotFoundError"):
        return "a failed import"
    if facts.error_type == "Failed":
        return "an explicit fail, not a comparison"
    if facts.error_type != "AssertionError":
        return f"a runtime exception ({facts.error_type})"
    tree = ast.parse(test_file.read_text(encoding="utf-8"))
    parts = test_name.split("::")
    intended = _find_intended(tree, parts)
    candidates: list[ast.Assert] = []
    all_asserts: list[ast.Assert] = []
    _collect_asserts(tree, intended, [], candidates, all_asserts)
    named = [node for node in candidates if marker in ast.unparse(node)]
    if not named:
        return "not judged: no assert statement of the test file carries the marker"
    if len(named) > 1:
        return f"not judged: {len(named)} assert statements of the test file carry the marker"
    node = named[0]
    if isinstance(node.test, ast.Constant):
        return "not judged: the named assert statement compares nothing"
    if Path(facts.path).resolve() != test_file.resolve():
        return "the assertion was raised outside the test file"
    if not (node.lineno <= facts.line <= (node.end_lineno or node.lineno)):
        return "the intended test failed on an assertion not tied to the clause"
    for other in all_asserts:
        if other is not node and other.lineno <= facts.line <= (
            other.end_lineno or other.lineno
        ):
            return "not judged: the failing line holds more than one assert statement"
    return "caught"


def _find_intended(node: ast.AST, parts: list[str]) -> ast.AST | None:
    if not parts:
        return (
            node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
        )
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        if node.name != parts[0]:
            return None
        if len(parts) == 1:
            return (
                node
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                else None
            )
        for child in ast.iter_child_nodes(node):
            found = _find_intended(child, parts[1:])
            if found is not None:
                return found
        return None
    for child in ast.iter_child_nodes(node):
        found = _find_intended(child, parts)
        if found is not None:
            return found
    return None


def _collect_asserts(
    node: ast.AST,
    intended: ast.AST | None,
    stack: list[ast.AST],
    candidates: list[ast.Assert],
    all_asserts: list[ast.Assert],
) -> None:
    if isinstance(node, ast.Assert):
        all_asserts.append(node)
        excluded = any(
            isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and fn.name.startswith("test")
            and fn is not intended
            for fn in stack
        )
        if not excluded:
            candidates.append(node)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        stack.append(node)
    for child in ast.iter_child_nodes(node):
        _collect_asserts(child, intended, stack, candidates, all_asserts)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        stack.pop()
