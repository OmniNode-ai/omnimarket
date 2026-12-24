# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who uses each name that changed between the base and head graphs (OMN-21054)."""

from __future__ import annotations

from omnimarket.models.model_enola_graph_result import (
    ModelEnolaCallers,
    ModelEnolaCallSite,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    GraphSymbol,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_findings import ReadText
from omnimarket.nodes.node_enola_graph_effect.handlers.signature_calls import calls_to


def _sites(
    graph: CodeGraph, symbol: GraphSymbol, read: ReadText
) -> list[ModelEnolaCallSite]:
    """The lines that use the symbol; a use with no call gives the user's own line."""
    name, short = symbol.name, symbol.short
    users = graph.users_of(name)
    if short == "__init__":
        name = name.rpartition(".")[0]
        short, users = name.rpartition(".")[2], graph.users_of(name)
    found: dict[tuple[str, int], ModelEnolaCallSite] = {}
    for user, path, test in users:
        caller = graph.symbols.get(user)
        first, last = (caller.line, caller.end_line) if caller else (1, 1 << 30)
        text = read(path)
        calls = list(calls_to(text, short, first, last)) if text else []
        for line in [call.lineno for call in calls] or [first]:
            found[(path, line)] = ModelEnolaCallSite(
                path=path, line=line, caller=user, is_test=test
            )
    # Code before tests, so a limit drops test callers first.
    return sorted(found.values(), key=lambda s: (s.is_test, s.path, s.line))


def changed_name_callers(
    base: CodeGraph,
    head: CodeGraph,
    read_base: ReadText,
    read_head: ReadText,
    limit: int,
) -> tuple[ModelEnolaCallers, ...]:
    """One entry per added, changed or removed symbol, its sites cut at ``limit``."""
    changes = [
        (symbol, "added" if symbol.name not in base.symbols else "changed", head)
        for symbol in head.symbols.values()
        if symbol.name not in base.symbols
        or base.symbols[symbol.name].body_hash != symbol.body_hash
    ]
    changes += [
        (symbol, "removed", base)
        for symbol in base.symbols.values()
        if symbol.name not in head.symbols
    ]
    entries = []
    for symbol, change, graph in changes:
        if symbol.is_test:
            continue
        sites = _sites(graph, symbol, read_base if change == "removed" else read_head)
        entries.append(
            ModelEnolaCallers(
                symbol=symbol.name,
                path=symbol.path,
                line=symbol.line,
                end_line=max(symbol.line, symbol.end_line),
                change=change,
                sites=tuple(sites[:limit]),
                total=len(sites),
            )
        )
    return tuple(sorted(entries, key=lambda e: (e.path, e.line, e.symbol)))
