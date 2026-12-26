# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the reads that ask the settings store first, in parsed Python source.

Pure: a syntax tree in, the reads out. The unsettable-record list test and the undeclared read check share it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

READERS = frozenset({"load_store_setting", "load_structured_overlay"})


def assignments_of(tree: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Every `name = value` of a module or function, a chained one once per name, and each argument default."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield target, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield node.target, node.value
        elif isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            pairs = [
                *zip(reversed(positional), reversed(node.defaults), strict=False),
                *zip(node.kwonlyargs, node.kw_defaults, strict=True),
            ]
            for arg, value in pairs:
                if value is not None:
                    yield ast.Name(id=arg.arg), value


def imports_of(tree: ast.AST) -> dict[str, tuple[str, str]]:
    """The name bound here to the (module, original name) it was imported from."""
    return {
        a.asname or a.name: (n.module, a.name)
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module
        for a in n.names
    }


def keyword_value(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _files_only(call: ast.Call) -> bool:
    value = keyword_value(call, "store")
    return isinstance(value, ast.Constant) and value.value is None


def _argument(call: ast.Call, position: int, name: str) -> ast.expr | None:
    return (
        call.args[position] if len(call.args) > position else keyword_value(call, name)
    )


def calls_of_readers(
    tree: ast.AST,
) -> Iterator[tuple[ast.expr | None, ast.expr | None, ast.Call]]:
    """(name expression, model expression, the call) for each read that asks the store, whatever the reader is called here."""
    imports = imports_of(tree)
    partials = {"partial", *(k for k, v in imports.items() if v[1] == "partial")}
    # Another name of a reader -> (files only, the record name is already bound into it, the model bound into it).
    aliases: dict[str, tuple[bool, bool, ast.expr | None]] = {
        k: (False, False, None) for k, v in imports.items() if v[1] in READERS
    }

    def reader(expr: ast.expr) -> tuple[bool, bool, ast.expr | None] | None:
        if isinstance(expr, ast.Call):
            called = getattr(expr.func, "id", getattr(expr.func, "attr", None))
            if called not in partials or not expr.args:
                return None
            inner = reader(expr.args[0])
            if inner is None:
                return None
            bound = len(expr.args) > 1 or keyword_value(expr, "overlay_id") is not None
            model = _argument(expr, 2, "model")
            return (
                inner[0] or _files_only(expr),
                inner[1] or bound,
                model if model is not None else inner[2],
            )
        if not isinstance(expr, ast.Name | ast.Attribute):
            return None
        text = ast.unparse(expr)
        if text in aliases:
            return aliases[text]
        last = expr.id if isinstance(expr, ast.Name) else expr.attr
        return (False, False, None) if last in READERS else None

    assignments = list(assignments_of(tree))
    grew = True
    while grew:
        grew = False
        for target, value in assignments:
            state = reader(value)
            key = ast.unparse(target)
            if state is not None and key not in aliases and key not in READERS:
                aliases[key] = state
                grew = True

    used = {id(value) for _, value in assignments}
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for call in calls:
        used.add(id(call.func))
        state = reader(call.func)
        if state is not None and not state[1] and not (state[0] or _files_only(call)):
            model = _argument(call, 1, "model")
            yield (
                _argument(call, 0, "overlay_id"),
                model if model is not None else state[2],
                call,
            )
    for call in calls:
        state = reader(call)
        if state is None or state[0]:
            continue
        if state[1]:
            arg = _argument(call, 1, "overlay_id")
            if arg is not None:
                yield arg, state[2], call
        elif id(call) not in used:
            yield None, state[2], call


__all__ = [
    "READERS",
    "assignments_of",
    "calls_of_readers",
    "imports_of",
    "keyword_value",
]
