# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which other nodes' overlay documents a node reads, taken from its source (OMN-28242).

Two shapes count. A node's module imports ``omnimarket.nodes.<other>.overlay``; or a module of the node, or a shared
``omnimarket.handlers`` module it imports, imports ``subprocess`` and holds ``omnimarket.nodes.<other>`` as a string, which is that
node run as a process. A run node's own overlay imports count too, because the process reads them. Shared modules are followed one
step: a deeper walk reaches the settings store's own bootstrap readers from every node.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable

SHARED_PACKAGE = "omnimarket.handlers"
_NODE_MODULE = re.compile(r"omnimarket\.nodes\.(node_\w+)")
_OVERLAY_IMPORT = re.compile(r"omnimarket\.nodes\.(node_\w+)\.overlay")

ReadSource = Callable[[str], str | None]
ListNode = Callable[[str], tuple[str, ...]]


def _imported(tree: ast.AST) -> set[str]:
    """Every dotted name an import statement of the module could load."""
    names: set[str] = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.ImportFrom) and item.module and not item.level:
            names.add(item.module)
            names.update(f"{item.module}.{alias.name}" for alias in item.names)
        elif isinstance(item, ast.Import):
            names.update(alias.name for alias in item.names)
    return names


def _run_as_process(tree: ast.AST, imported: set[str]) -> set[str]:
    if "subprocess" not in imported:
        return set()
    return {
        match.group(1)
        for item in ast.walk(tree)
        if isinstance(item, ast.Constant)
        and isinstance(item.value, str)
        and (match := _NODE_MODULE.fullmatch(item.value))
    }


def _overlay_imports(imported: set[str]) -> set[str]:
    return {
        match.group(1)
        for name in imported
        if (match := _OVERLAY_IMPORT.fullmatch(name))
    }


def _parsed(path: str, read: ReadSource) -> ast.Module | None:
    text = read(path)
    if text is None:
        return None
    try:
        return ast.parse(text, filename=path)
    except SyntaxError as exc:
        raise ValueError(f"{path} does not parse (line {exc.lineno})") from None


def _shared_runs(imported: set[str], read: ReadSource) -> set[str]:
    runs: set[str] = set()
    for name in imported:
        if not name.startswith(f"{SHARED_PACKAGE}."):
            continue
        stem = "src/" + name.replace(".", "/")
        for path in (f"{stem}.py", f"{stem}/__init__.py"):
            tree = _parsed(path, read)
            if tree is not None:
                runs |= _run_as_process(tree, _imported(tree))
    return runs


def overlay_reads_of_node(node: str, read: ReadSource, list_node: ListNode) -> set[str]:
    """The other nodes whose overlay ``node`` reads; ``read`` answers a repo path and ``list_node`` a node's ``.py`` paths."""
    loaded: set[str] = set()
    runs: set[str] = set()
    for path in list_node(node):
        tree = _parsed(path, read)
        if tree is None:
            continue
        imported = _imported(tree)
        loaded |= _overlay_imports(imported)
        runs |= _run_as_process(tree, imported) | _shared_runs(imported, read)
    runs.discard(node)
    for other in runs:
        for path in list_node(other):
            tree = _parsed(path, read)
            if tree is not None:
                loaded |= _overlay_imports(_imported(tree))
    return (loaded | runs) - {node}
