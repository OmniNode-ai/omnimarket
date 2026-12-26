# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay keys the source reads through the settings store that no settable_settings row declares (OMN-26424).

A read is a call of a store-first reader with an overlay id and a model; its keys are the model's fields. A key is
declared when a row of that overlay id covers it: a whole-document row, or a row whose path starts at the key (a path
starting at a ``{name}`` placeholder covers every key). ``schema_version`` is no setting and is not judged. A read whose overlay id or model the source does not spell out
is one finding of its own, so it cannot hide a key. Pure: source texts in, findings out.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from typing import Any

from omnimarket.models.overlay_store.model_overlay_store import overlay_id_covered
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.store_reader_calls import (
    READERS,
    assignments_of,
    calls_of_readers,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelSetterUndeclaredKey,
)

UNRESOLVED_KEY = "*"
# The format marker of a document, written with its first record; no operator sets it.
_FORMAT_KEYS = frozenset({"schema_version"})
_ROOT_BASES = frozenset({"BaseModel", "object"})
_PACKAGE = "omnimarket"


class _Sources:
    """The package's parsed modules, keyed by path relative to the package directory."""

    def __init__(self, documents: dict[str, str]) -> None:
        self._documents = documents
        self._trees: dict[str, ast.Module] = {}

    def tree(self, path: str) -> ast.Module:
        if path not in self._trees:
            self._trees[path] = ast.parse(self._documents[path])
        return self._trees[path]

    def module(self, path: str, node: ast.ImportFrom) -> str | None:
        """The path of the module an import statement of ``path`` names, when the package holds it."""
        if node.level:
            parts = path.split("/")[: -node.level]
        else:
            head, _, _rest = (node.module or "").partition(".")
            if head != _PACKAGE:
                return None
            parts = []
        dotted = (node.module or "").split(".") if node.module else []
        parts += dotted if node.level else dotted[1:]
        base = "/".join(parts)
        for candidate in (f"{base}.py", f"{base}/__init__.py".lstrip("/")):
            if candidate in self._documents:
                return candidate
        return None

    def lookup(
        self, path: str, name: str, seen: frozenset[tuple[str, str]] = frozenset()
    ) -> tuple[str, ast.AST] | None:
        """Where ``name`` of module ``path`` is defined: a class, or the value it is assigned."""
        if (path, name) in seen:
            return None
        seen |= {(path, name)}
        tree = self.tree(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == name:
                return path, node
        for target, value in assignments_of(tree):
            if isinstance(target, ast.Name) and target.id == name:
                if isinstance(value, ast.Name):
                    return self.lookup(path, value.id, seen)
                return path, value
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    other = self.module(path, node)
                    return self.lookup(other, alias.name, seen) if other else None
        return None

    def string(self, path: str, name: str) -> str | None:
        found = self.lookup(path, name)
        value = found[1] if found else None
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        return None

    def fields(
        self, path: str, node: ast.ClassDef, seen: frozenset[str] = frozenset()
    ) -> set[str] | None:
        """The keys a document of this model carries, or None where the source does not show them."""
        found: set[str] = set()
        for base in node.bases:
            name = ast.unparse(base).split("[")[0]
            if name in _ROOT_BASES:
                continue
            resolved = self.lookup(path, name)
            if resolved is None or not isinstance(resolved[1], ast.ClassDef):
                return None
            if name in seen:
                return None
            inherited = self.fields(resolved[0], resolved[1], seen | {name})
            if inherited is None:
                return None
            found |= inherited
        for item in node.body:
            if not isinstance(item, ast.AnnAssign) or not isinstance(
                item.target, ast.Name
            ):
                continue
            key = item.target.id
            if key.startswith("_") or key == "model_config":
                continue
            if "ClassVar" in ast.unparse(item.annotation):
                continue
            if isinstance(item.value, ast.Call):
                for keyword in item.value.keywords:
                    if keyword.arg == "alias" and isinstance(
                        keyword.value, ast.Constant
                    ):
                        key = str(keyword.value.value)
            found.add(key)
        return found


def _contract_value(expr: ast.expr, contract: Any) -> str | None:
    """``contract["overlay"]["overlay_id"]`` or ``rt.overlay.overlay_id``, when the node's contract holds one such string."""
    keys: list[str] = []
    while isinstance(expr, ast.Subscript | ast.Attribute):
        if isinstance(expr, ast.Attribute):
            keys.insert(0, expr.attr)
        elif isinstance(expr.slice, ast.Constant):
            keys.insert(0, str(expr.slice.value))
        else:
            return None
        expr = expr.value
    if not keys or not isinstance(expr, ast.Name):
        return None
    values: set[str] = set()

    def walk(node: Any, trail: list[str]) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, [*trail, str(key)])
        elif isinstance(node, list):
            for child in node:
                walk(child, trail)
        elif trail[-len(keys) :] == keys and isinstance(node, str):
            values.add(node)

    walk(contract, [])
    return values.pop() if len(values) == 1 else None


def _overlay_id(
    sources: _Sources, path: str, expr: ast.expr | None, contracts: dict[str, Any]
) -> str | None:
    if isinstance(expr, ast.Call) and ast.unparse(expr.func) == "str" and expr.args:
        expr = expr.args[0]
    if isinstance(expr, ast.Constant):
        return expr.value if isinstance(expr.value, str) else None
    if isinstance(expr, ast.Name):
        return sources.string(path, expr.id)
    parts = path.split("/")
    if expr is None or parts[0] != "nodes" or len(parts) < 3:
        return None
    return _contract_value(expr, contracts.get(f"src/{_PACKAGE}/nodes/{parts[1]}"))


def _model_keys(sources: _Sources, path: str, expr: ast.expr | None) -> set[str] | None:
    if not isinstance(expr, ast.Name):
        return None
    found = sources.lookup(path, expr.id)
    if found is None or not isinstance(found[1], ast.ClassDef):
        return None
    return sources.fields(found[0], found[1])


def _covered(key: str, rows: list[dict[str, Any]]) -> bool:
    for row in rows:
        head = str(row.get("path", "")).split("/")[0]
        if row.get("whole_document") or head.startswith(("{", "[")) or head == key:
            return True
    return False


def _reads(
    sources: _Sources, documents: dict[str, str], contracts: dict[str, Any]
) -> Iterator[tuple[str, int, str | None, set[str] | None, str]]:
    for path, text in sorted(documents.items()):
        if "tests" in path.split("/") or not any(r in text for r in READERS):
            continue
        for name, model, call in calls_of_readers(sources.tree(path)):
            yield (
                path,
                call.lineno,
                _overlay_id(sources, path, name, contracts),
                _model_keys(sources, path, model),
                ast.unparse(name if name is not None else call),
            )


def setter_undeclared_keys(
    documents: dict[str, str],
    rows: list[dict[str, Any]],
    contracts: dict[str, Any],
) -> tuple[ModelSetterUndeclaredKey, ...]:
    """One finding per (overlay id, key) the source reads and no row covers, in a stable order."""
    by_overlay: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_overlay.setdefault(str(row.get("overlay_id")), []).append(row)
    sources = _Sources(documents)
    findings: dict[tuple[str, str], ModelSetterUndeclaredKey] = {}
    for path, line, overlay_id, keys, spelled in _reads(sources, documents, contracts):
        record = overlay_id or f"<{path}:{spelled}>"
        declared = by_overlay.get(record, []) + [
            row
            for row in rows
            if row.get("family")
            and overlay_id_covered(str(row.get("overlay_id")), True, record)
        ]
        if keys is None:
            missing = (
                set()
                if any(r.get("whole_document") for r in declared)
                else {UNRESOLVED_KEY}
            )
        else:
            missing = {k for k in keys - _FORMAT_KEYS if not _covered(k, declared)}
        for key in missing:
            findings.setdefault(
                (record, key),
                ModelSetterUndeclaredKey(
                    path=path, line=line, overlay_id=record, key=key
                ),
            )
    return tuple(findings[k] for k in sorted(findings))


__all__ = ["UNRESOLVED_KEY", "setter_undeclared_keys"]
