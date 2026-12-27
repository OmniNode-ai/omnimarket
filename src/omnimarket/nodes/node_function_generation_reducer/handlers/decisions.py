# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounded decisions of the loop, each written by a lab model and held by the tests (OMN-28423)."""

from __future__ import annotations

import ast
import textwrap
from collections import deque
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime


def keeps_answer(
    before: frozenset[str],
    after: frozenset[str],
    asked: str | None,
    seen: frozenset[frozenset[str]],
) -> bool:
    """Progress: more tests pass, or as many with the asked one among them in a set not seen before."""
    if len(after) > len(before):
        return True
    if len(after) == len(before) and asked in after and after not in seen:
        return True
    return False


def choose_failing_test(failing: Sequence[str], asked: Mapping[str, int]) -> str:
    """The failing test asked about least often, by name when equal."""
    return min(failing, key=lambda test_id: (asked.get(test_id, 0), test_id))


def proven_by(
    passed: frozenset[str], wrong_failures: Mapping[str, str]
) -> frozenset[str]:
    """Checks a correct body passed and a wrong body failed at their own assertion."""
    return frozenset(
        check_id for check_id in passed if wrong_failures.get(check_id) == "assertion"
    )


def reaching(target: str, calls: Mapping[str, Collection[str]]) -> frozenset[str]:
    """The target and every function that reaches it, directly or through others."""
    callers: dict[str, list[str]] = {}
    for caller, callees in calls.items():
        for callee in callees:
            callers.setdefault(callee, []).append(caller)
    visited = {target}
    queue = deque([target])
    while queue:
        for caller in callers.get(queue.popleft(), []):
            if caller not in visited:
                visited.add(caller)
                queue.append(caller)
    return frozenset(visited)


def overdue_calls(
    waiting: Mapping[str, datetime | None], now: datetime, limit_seconds: int
) -> tuple[list[str], list[str]]:
    """Calls a tick sees for the first time, and calls unanswered for the stored time."""
    to_stamp: list[str] = []
    expired: list[str] = []
    for call_id, value in waiting.items():
        if value is None:
            to_stamp.append(call_id)
        elif (now - value).total_seconds() >= limit_seconds:
            expired.append(call_id)
    return (to_stamp, expired)


def choose_blame(
    blames: Mapping[str, tuple[str, int, int]], asked: Mapping[str, int]
) -> str:
    """The failing check to act on: helper before caller, deepest first, then the contract's order."""
    rank = {"helper": 0, "caller": 1}
    assignable = [check for check, blame in blames.items() if blame[0] in rank]
    if not assignable:
        return ""
    return min(
        assignable,
        key=lambda c: (
            rank[blames[c][0]],
            -blames[c][1],
            asked.get(c, 0),
            blames[c][2],
            c,
        ),
    )


def oscillates(history: Sequence[str]) -> bool:
    """True only when the last three entries are A, B, A, with A not ending in '#'."""
    if len(history) < 3:
        return False
    third_last, middle, last = history[-3], history[-2], history[-1]
    return last == third_last and last != middle and not last.endswith("#")


def forbidden_construct(
    body: str, function: str, allowed: Collection[str], others: Collection[str]
) -> str:
    """Return "" when the body is allowed, else a short sentence naming the construct."""
    try:
        tree = ast.parse("def probe():\n" + textwrap.indent(body, "    "))
    except SyntaxError:
        return ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            return "Import statements are forbidden."
        if isinstance(node, ast.ImportFrom):
            return "From-import statements are forbidden."
        if isinstance(node, ast.Global):
            return "Global statements are forbidden."
        if isinstance(node, ast.Nonlocal):
            return "Nonlocal statements are forbidden."
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name in others and name not in allowed and name != function:
                return f"Calls to {name} are forbidden."
    return ""


def sent_code(body: str, known: str) -> str:
    """A function body as it may be shown in a question: nothing a check wrote into it."""
    try:
        tree = ast.parse("def probe():\n" + textwrap.indent(body, "    "))
    except SyntaxError:
        return ""
    func = tree.body[0]
    assert isinstance(func, ast.FunctionDef)

    def visit(node: ast.AST) -> None:
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                if value and all(isinstance(item, ast.stmt) for item in value):
                    setattr(node, field, process(value) or [ast.Pass()])
                else:
                    for item in value:
                        if isinstance(item, ast.AST):
                            visit(item)
            elif isinstance(value, ast.AST):
                visit(value)

    def process(stmts: list[ast.stmt]) -> list[ast.stmt]:
        kept = [
            stmt
            for stmt in stmts
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))
        ]
        for stmt in kept:
            visit(stmt)
        return kept

    func.body = process(func.body)
    if not func.body:
        return ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bytes):
                node.value = b""
            elif (
                isinstance(node.value, str)
                and len(node.value) > 2  # too short to carry an error
                and node.value not in known
            ):
                node.value = ""
    return "\n".join(ast.unparse(stmt) for stmt in func.body)


__all__ = [
    "choose_blame",
    "choose_failing_test",
    "forbidden_construct",
    "keeps_answer",
    "oscillates",
    "overdue_calls",
    "proven_by",
    "reaching",
    "sent_code",
]
