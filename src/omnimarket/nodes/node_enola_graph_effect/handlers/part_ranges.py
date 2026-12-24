# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the first-party names the named files import are defined."""

from __future__ import annotations

import ast
from collections.abc import Collection, Sequence

from omnimarket.models.enola_graph import ModelEnolaPart, ModelEnolaPartReading
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    GraphSymbol,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_findings import ReadText
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaRepo,
)


def _resolve_module(node: ast.ImportFrom, file: str, repo: ModelEnolaRepo) -> str:
    if node.level == 0:
        return node.module or ""
    parts = file.removeprefix(repo.source_prefix).split("/")[:-1]
    drop = node.level - 1
    if drop:
        parts = parts[:-drop]
    if node.module:
        parts = [*parts, *node.module.split(".")]
    return ".".join(parts)


def _part(imported_by: str, name: str, symbol: GraphSymbol | None) -> ModelEnolaPart:
    if symbol is None:
        return ModelEnolaPart(
            imported_by=imported_by, name=name, path=None, line=None, end_line=None
        )
    return ModelEnolaPart(
        imported_by=imported_by,
        name=name,
        path=symbol.path,
        line=symbol.line,
        end_line=max(symbol.line, symbol.end_line),
    )


def _link_from(
    graph: CodeGraph, repo: ModelEnolaRepo, file: str, module: str, imported: str
) -> GraphSymbol | None:
    if not module or module.split(".", 1)[0] != repo.root_package:
        return None
    module_path = module.replace(".", "/")
    for key in (
        f"{repo.source_prefix}{module_path}.{imported}",
        f"{repo.source_prefix}{module_path}/__init__.{imported}",
    ):
        symbol = graph.symbols.get(key)
        if symbol is not None:
            return symbol
    matches: dict[str, GraphSymbol] = {}
    for source, symbol in graph.symbols.items():
        if symbol.path != file:
            continue
        for target in graph.uses.get(source, ()):
            candidate = graph.symbols.get(target)
            if candidate is not None and candidate.short == imported:
                matches[target] = candidate
    if len(matches) == 1:
        return next(iter(matches.values()))
    return None


def part_reading(
    graph: CodeGraph,
    repo: ModelEnolaRepo,
    sha: str,
    files: Sequence[str],
    packages: Collection[str],
    read: ReadText,
) -> ModelEnolaPartReading:
    wanted = frozenset(packages)
    files_read: list[str] = []
    files_unread: list[str] = []
    parts: list[ModelEnolaPart] = []
    seen: set[tuple[str, str]] = set()
    for file in files:
        if not file.endswith(".py"):
            files_unread.append(file)
            continue
        text = read(file)
        if text is None:
            files_unread.append(file)
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            files_unread.append(file)
            continue
        files_read.append(file)
        nodes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        nodes.sort(key=lambda node: (node.lineno, node.col_offset))
        for node in nodes:
            if isinstance(node, ast.ImportFrom):
                module = _resolve_module(node, file, repo)
                for alias in node.names:
                    if alias.name == "*":
                        name = f"{module}.*" if module else "*"
                        if name.split(".", 1)[0] not in wanted:
                            continue
                        if (file, name) in seen:
                            continue
                        seen.add((file, name))
                        parts.append(_part(file, name, None))
                    else:
                        name = f"{module}.{alias.name}" if module else alias.name
                        if name.split(".", 1)[0] not in wanted:
                            continue
                        if (file, name) in seen:
                            continue
                        seen.add((file, name))
                        symbol = (
                            _link_from(graph, repo, file, module, alias.name)
                            if module
                            else None
                        )
                        parts.append(_part(file, name, symbol))
            else:
                for alias in node.names:
                    name = alias.name
                    if name.split(".", 1)[0] not in wanted:
                        continue
                    if (file, name) in seen:
                        continue
                    seen.add((file, name))
                    parts.append(_part(file, name, None))
    return ModelEnolaPartReading(
        repo=repo.name,
        sha=sha,
        files_read=tuple(files_read),
        files_unread=tuple(files_unread),
        parts=tuple(parts),
    )
