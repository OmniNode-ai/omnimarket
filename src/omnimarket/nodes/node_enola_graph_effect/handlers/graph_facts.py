# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tool's fact stream, reduced to the edges the findings need."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

_USES = frozenset({"calls", "instantiates", "names", "implements", "handled_by"})


class GraphSymbol(NamedTuple):
    fact_id: str
    name: str
    kind: str
    path: str
    line: int
    end_line: int
    body_hash: str
    is_test: bool
    entered_by_framework: bool

    @property
    def short(self) -> str:
        return self.name.rsplit(".", 1)[-1]


class ContractBinding(NamedTuple):
    contract: str
    line: int
    module: str
    class_name: str
    target: str | None


class DispatchTarget(NamedTuple):
    symbol: str
    path: str
    line: int
    registry: str
    key: str
    value: str


class CodeGraph(NamedTuple):
    """``users`` maps a symbol name to the (source name, path, is test) that use it."""

    symbols: Mapping[str, GraphSymbol]
    members: Mapping[str, tuple[str, ...]]
    users: Mapping[str, tuple[tuple[str, str, bool], ...]]
    uses: Mapping[str, tuple[str, ...]]
    handler_refs: tuple[ContractBinding, ...]
    dispatch_tables: int
    dispatch_unknown: tuple[DispatchTarget, ...]
    fact_count: int

    def with_members(self, name: str) -> tuple[str, ...]:
        return (name, *self.members.get(name, ()))

    def users_of(self, name: str) -> list[tuple[str, str, bool]]:
        """Uses of a symbol or its members from outside the symbol itself."""
        own = f"{name}."
        return [
            user
            for each in self.with_members(name)
            for user in self.users.get(each, ())
            if user[0] != name and not user[0].startswith(own)
        ]


def is_test_path(path: str) -> bool:
    """Tests, and the ``testing`` packages that exist to serve them."""
    parts = path.split("/")
    leaf = parts[-1]
    return (
        not {"tests", "testing"}.isdisjoint(parts[:-1])
        or leaf == "conftest.py"
        or (leaf.startswith("test_") and leaf.endswith(".py"))
    )


def read_graph(lines: Iterable[str]) -> CodeGraph:
    symbols: dict[str, GraphSymbol] = {}
    users: dict[str, set[tuple[str, str, bool]]] = defaultdict(set)
    uses: dict[str, set[str]] = defaultdict(set)
    refs: list[ContractBinding] = []
    unknown: list[DispatchTarget] = []
    tables = count = 0
    for line in lines:
        if not line.strip():
            continue
        fact: dict[str, Any] = json.loads(line)
        count += 1
        kind, name = str(fact["kind"]), str(fact["name"])
        path = str(fact.get("file") or "")
        props: dict[str, Any] = fact.get("props") or {}
        test = kind == "test_ref" or is_test_path(path)
        if kind == "symbol":
            symbols[name] = GraphSymbol(
                fact_id=str(fact.get("id") or ""),
                name=name,
                kind=str(props.get("symbol_kind") or ""),
                path=path,
                line=int(fact.get("line") or 1),
                end_line=int(fact.get("end_line") or fact.get("line") or 1),
                body_hash=str(props.get("body_hash") or ""),
                is_test=test,
                entered_by_framework=bool(
                    props.get("framework_registered")
                    or props.get("cli_command")
                    or props.get("command")
                ),
            )
        for site in props.get("dispatch_sites") or ():
            tables += 1
            unknown.extend(
                DispatchTarget(
                    symbol=name,
                    path=path,
                    line=int(site.get("line") or 1),
                    registry=str(site.get("registry") or ""),
                    key=str(target.get("key") or ""),
                    value=" ".join(str(target.get("value") or "").split()),
                )
                for target in site.get("targets") or ()
                if not target.get("target")
            )
        refs.extend(
            ContractBinding(
                contract=path,
                line=int(ref.get("line") or 1),
                module=str(ref.get("module") or ""),
                class_name=str(ref.get("class") or ""),
                target=ref.get("target")
                if ref.get("resolution") == "resolved"
                else None,
            )
            for ref in props.get("handler_refs") or ()
        )
        for relation in fact.get("relations") or ():
            if relation.get("kind") in _USES and relation.get("target_id"):
                target = str(relation["target"])
                users[target].add((name, path, test))
                uses[name].add(target)
    members: dict[str, list[str]] = defaultdict(list)
    for name in symbols:
        owner = name.rpartition(".")[0]
        if owner in symbols:
            members[owner].append(name)
    return CodeGraph(
        symbols=symbols,
        members={owner: tuple(sorted(names)) for owner, names in members.items()},
        users={name: tuple(sorted(found)) for name, found in users.items()},
        uses={name: tuple(sorted(found)) for name, found in uses.items()},
        handler_refs=tuple(refs),
        dispatch_tables=tables,
        dispatch_unknown=tuple(unknown),
        fact_count=count,
    )


def reached_by_tests(graph: CodeGraph) -> set[str]:
    """Every symbol some test reaches through the graph's edges, at any depth."""
    pending = {
        target
        for target, found in graph.users.items()
        if any(test for _, _, test in found)
    }
    reached: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        pending.update(graph.uses.get(name, ()))
        # A class a test builds runs its constructor, never all its methods.
        if f"{name}.__init__" in graph.symbols:
            pending.add(f"{name}.__init__")
    return reached
