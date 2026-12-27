# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Join the parts of a split code job onto their modules by name, or refuse (OMN-28244). Pure.

Each answer holds the definitions one part wrote for its module. A definition is a top-level function, class or
assignment, or a member of a class (``Class.member``). A declared name matches a definition by its last part. A join is
refused when a declared name is missing, when a part writes a name another part owns, when two parts write one name
differently, when an answer does not parse, or when the joined module uses a name nothing in it defines or imports
that the base module did not already use unbound.
"""

from __future__ import annotations

import ast
import re
import textwrap
from typing import Literal

from omnimarket.handlers.python_names import unbound_names
from omnimarket.models.model_code_job import ModelCodeSource
from omnimarket.models.model_delegation_split_recombine import (
    ModelCodeJoinRefusal,
    ModelDelegationRecombineRequest,
    ModelDelegationRecombineResult,
    ModelDelegationUnitAnswer,
)

_FENCE = re.compile(r"^```(?:python|py)?[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _references(node: ast.stmt, name: str) -> bool:
    return any(
        (isinstance(child, ast.Name) and child.id == name)
        or (isinstance(child, ast.Global) and name in child.names)
        for child in ast.walk(node)
    )


def _short(name: str) -> str:
    return name.rpartition(".")[2]


def _name(node: ast.stmt) -> str:
    """The name a statement defines, or empty."""
    if isinstance(node, _DEFS):
        return node.name
    target: ast.expr | None = None
    if isinstance(node, ast.Assign):
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign):
        target = node.target
    return target.id if isinstance(target, ast.Name) else ""


def _span(lines: list[str], node: ast.stmt) -> tuple[int, int]:
    """Line range of a statement with its decorators and the comments above it."""
    decorators = getattr(node, "decorator_list", [])
    start = min([node.lineno, *(d.lineno for d in decorators)]) - 1
    while start > 0 and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    return start, node.end_lineno or node.lineno


def _definitions(
    source: str,
) -> tuple[dict[str, tuple[ast.stmt, str]], list[ast.stmt]]:
    """``name`` or ``Class.member`` -> (node, dedented text), and the imports."""
    tree = ast.parse(source)
    lines = source.split("\n")
    found: dict[str, tuple[ast.stmt, str]] = {}
    imports: list[ast.stmt] = []

    def keep(key: str, node: ast.stmt) -> None:
        start, end = _span(lines, node)
        found[key] = (node, textwrap.dedent("\n".join(lines[start:end])))

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
        elif _name(node):
            keep(_name(node), node)
            if isinstance(node, ast.ClassDef):
                for member in node.body:
                    if _name(member):
                        keep(f"{node.name}.{_name(member)}", member)
    return found, imports


def _written(
    text: str, base: dict[str, tuple[ast.stmt, str]]
) -> tuple[dict[str, tuple[ast.stmt, str]], list[ast.stmt]]:
    """What one answer adds or changes, keyed as it sits in the module."""
    blocks = _FENCE.findall(text)
    found, imports = _definitions("\n\n".join(blocks) if blocks else text)
    changed: dict[str, tuple[ast.stmt, str]] = {}
    for key, (node, source) in found.items():
        head, _, member = key.partition(".")
        in_base_class = head in base and isinstance(base[head][0], ast.ClassDef)
        if member and not in_base_class:
            continue  # a new class is one definition
        if not member and in_base_class and isinstance(node, ast.ClassDef):
            continue  # a class written to hold members contributes its members
        if not member and key not in base and isinstance(node, _DEFS[:2]):
            args = [*node.args.posonlyargs, *node.args.args]
            owner = next((k for k in base if _short(k) == key and "." in k), "")
            if owner and args and args[0].arg in ("self", "cls"):
                key = owner
        if key in base and ast.dump(base[key][0]) == ast.dump(node):
            continue  # a restatement of what is there
        changed[key] = (node, source)
    return changed, imports


def _put(source: str, key: str, text: str) -> str:
    """Replace the definition ``key``, or add it where its kind belongs."""
    lines = source.split("\n")
    body = ast.parse(source).body
    head, _, member = key.partition(".")
    owner = next((n for n in body if _name(n) == head), None)
    if member and isinstance(owner, ast.ClassDef):
        indent = " " * owner.body[0].col_offset
        new = textwrap.indent(text, indent).split("\n")
        for inner in owner.body:
            if _name(inner) == member:
                start, end = _span(lines, inner)
                return "\n".join(lines[:start] + new + lines[end:])
        end = owner.end_lineno or owner.lineno
        return "\n".join([*lines[:end], "", *new, *lines[end:]])
    if owner is not None:
        start, end = _span(lines, owner)
        return "\n".join(lines[:start] + text.split("\n") + lines[end:])
    if text.lstrip().startswith(("def ", "async def ", "class ", "@")):
        stop = next((n for n in body if _name(n) == "__all__"), None)
    else:
        stop = next((n for n in body if isinstance(n, _DEFS)), None)
    if stop is None:
        kept = source.rstrip("\n")
        return (f"{kept}\n\n\n" if kept else "") + f"{text}\n"
    at = _span(lines, stop)[0]
    return "\n".join(lines[:at] + text.split("\n") + ["", ""] + lines[at:])


def _add_import(source: str, node: ast.stmt) -> str:
    """Add an import after the last one, unless the module already holds it."""
    body = ast.parse(source).body
    if isinstance(node, ast.ImportFrom) and node.module == "__future__":
        return source
    if any(ast.dump(old) == ast.dump(node) for old in body):
        return source
    lines = source.split("\n")
    ends = [
        n.end_lineno or n.lineno
        for n in body
        if isinstance(n, (ast.Import, ast.ImportFrom))
    ]
    if not ends and body and isinstance(body[0], ast.Expr):
        ends = [body[0].end_lineno or body[0].lineno]  # after the docstring
    at = max(ends, default=0)
    return "\n".join([*lines[:at], ast.unparse(node), *lines[at:]])


def join_code(
    request: ModelDelegationRecombineRequest,
    answers: list[ModelDelegationUnitAnswer],
) -> ModelDelegationRecombineResult:
    """The modules with every part's definitions, or the refusals by part and name."""
    base = {item.path: item.source for item in request.base_sources}
    parsed = {path: _definitions(source)[0] for path, source in base.items()}
    owners = {_short(n): a.unit_id for a in answers for n in a.owned_names}
    refusals: list[ModelCodeJoinRefusal] = []
    changes: dict[str, dict[str, tuple[ast.stmt, str]]] = {}
    imports: dict[str, list[ast.stmt]] = {}
    defined: set[tuple[str, str]] = set()
    unparsed: set[str] = set()
    contributions: dict[str, list[tuple[str, ast.stmt]]] = {}

    def refuse(
        unit_id: str,
        name: str,
        reason: Literal[
            "missing_name",
            "foreign_name",
            "conflicting_name",
            "unparsable_answer",
            "undefined_name",
        ],
        owner: str = "",
    ) -> None:
        refusals.append(
            ModelCodeJoinRefusal(
                unit_id=unit_id, name=name, reason=reason, owner_unit_id=owner
            )
        )

    for answer in answers:
        try:
            found, more = _written(answer.answer, parsed[answer.path])
        except SyntaxError:
            refuse(answer.unit_id, "", "unparsable_answer")
            unparsed.add(answer.unit_id)
            continue
        module = changes.setdefault(answer.path, {})
        imports.setdefault(answer.path, []).extend(more)
        for key, (node, text) in found.items():
            name = _short(key)
            owner = owners.get(name, "")
            if owner and owner != answer.unit_id:
                refuse(answer.unit_id, name, "foreign_name", owner)
                continue
            defined.add((answer.unit_id, name))
            contributions.setdefault(answer.path, []).append((answer.unit_id, node))
            if key not in module:
                module[key] = (node, text)
            elif ast.dump(module[key][0]) != ast.dump(node):
                refuse(answer.unit_id, name, "conflicting_name")
    for answer in answers:
        for owned in answer.owned_names:
            if answer.unit_id in unparsed:
                continue
            if (answer.unit_id, _short(owned)) not in defined:
                refuse(answer.unit_id, _short(owned), "missing_name")
    for declared in request.declared_names:
        if _short(declared) not in owners:
            refuse(answers[0].unit_id, _short(declared), "missing_name")

    candidates: dict[str, str] = {}
    for path, source in base.items():
        if path not in changes:
            continue
        for key, (_, text) in changes[path].items():
            source = _put(source, key, text)
        for node in imports[path]:
            source = _add_import(source, node)
        ast.parse(source)
        candidates[path] = source
    for path, source in candidates.items():
        for name in sorted(unbound_names(source) - unbound_names(base[path])):
            owner = owners.get(name, "")
            if owner and (owner, name) not in defined:
                continue  # already refused as a missing name
            users = [
                unit_id
                for unit_id, node in contributions.get(path, [])
                if _references(node, name)
            ] or [next(a.unit_id for a in answers if a.path == path)]
            for unit_id in dict.fromkeys(users):
                refuse(unit_id, name, "undefined_name")

    modules: list[ModelCodeSource] = []
    if not refusals:
        for path, source in candidates.items():
            modules.append(ModelCodeSource(path=path, source=source))
    return ModelDelegationRecombineResult(
        task_id=request.task_id,
        task_class=request.task_class,
        answer="\n\n".join(module.source for module in modules),
        findings=(),
        status="refused" if refusals else "joined",
        refusals=tuple(refusals),
        modules=tuple(modules),
    )


__all__ = ["join_code"]
