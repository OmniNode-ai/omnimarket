# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Claims from the graph, each settled against the source text or marked unknown.

The graph proposes and the text decides: a claim that something is absent holds
only while no other file mentions the name. A mention the graph has no edge for
makes the claim unknown and is quoted, never dropped.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from typing import NamedTuple

from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    GraphSymbol,
    is_test_path,
    reached_by_tests,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    EnolaFindingType,
    ModelEnolaFinding,
    ModelEnolaPlace,
    ModelEnolaRepo,
)

_WORD = re.compile(r"\w+")
_EXPORT_LINE = re.compile(r"^\s*[\"']\w+[\"'],?\s*$|^\s*__all__\b")
_QUOTED_USES = 3


class Mention(NamedTuple):
    path: str
    line: int
    text: str


Mentions = Callable[[Collection[str]], Mapping[str, tuple[Mention, ...]]]
ReadText = Callable[[str], str | None]


def index_mentions(
    files: Iterable[tuple[str, str]], names: Collection[str]
) -> dict[str, tuple[Mention, ...]]:
    """Every line of ``files`` that holds one of ``names`` as a whole word."""
    wanted = frozenset(names)
    return lines_by_name(
        (
            Mention(path, number, line.strip())
            for path, text in files
            if not wanted.isdisjoint(_WORD.findall(text))
            for number, line in enumerate(text.splitlines(), start=1)
        ),
        wanted,
    )


def lines_by_name(
    lines: Iterable[Mention], names: Collection[str]
) -> dict[str, tuple[Mention, ...]]:
    wanted = frozenset(names)
    found: dict[str, list[Mention]] = defaultdict(list)
    for mention in lines:
        for name in wanted.intersection(_WORD.findall(mention.text)):
            found[name].append(mention)
    return {name: tuple(places) for name, places in found.items()}


def _places(mentions: Iterable[Mention]) -> tuple[ModelEnolaPlace, ...]:
    return tuple(
        ModelEnolaPlace(path=m.path, line=m.line, note=m.text[:160])
        for m in list(mentions)[:_QUOTED_USES]
    )


def _is_comment(mention: Mention) -> bool:
    return mention.text.startswith("#") and not mention.path.endswith(".md")


def _is_plain_export(mention: Mention, exporters: Collection[str]) -> bool:
    """A re-export names the symbol without using it."""
    return bool(_EXPORT_LINE.match(mention.text)) or (
        mention.path.endswith("/__init__.py") and mention.path in exporters
    )


def _outside(
    symbol: GraphSymbol, mentions: Iterable[Mention]
) -> tuple[list[Mention], list[Mention]]:
    """The mentions that are neither the definition nor an export: (code, tests)."""
    package = symbol.path.rpartition("/")[0]
    exporters = {
        f"{'/'.join(package.split('/')[:depth])}/__init__.py"
        for depth in range(1, len(package.split("/")) + 1)
    }
    rest = [
        m
        for m in mentions
        if not (m.path == symbol.path and symbol.line <= m.line <= symbol.end_line)
        and not _is_plain_export(m, exporters)
        and not _is_comment(m)
    ]
    code = [m for m in rest if not is_test_path(m.path)]
    return code, [m for m in rest if is_test_path(m.path)]


def _module_paths(module: str, repo: ModelEnolaRepo) -> tuple[str, str]:
    base = f"{repo.source_prefix}{module.replace('.', '/')}"
    return f"{base}.py", f"{base}/__init__.py"


def contract_handlers(
    graph: CodeGraph, repo: ModelEnolaRepo, read: ReadText
) -> Iterator[ModelEnolaFinding]:
    """Contracts whose handler is gone, or that the graph could not follow."""
    for ref in graph.handler_refs:
        if ref.target is not None or is_test_path(ref.contract):
            continue
        dotted = f"{ref.module}.{ref.class_name}"
        evidence: tuple[ModelEnolaPlace, ...] = ()
        reason: str | None = None
        if ref.module.split(".", 1)[0] != repo.root_package:
            detail = f"the contract names {dotted}, which is in another repository"
            reason = "the module is outside the repository that was read"
        else:
            text = next(
                (
                    (path, found)
                    for path in _module_paths(ref.module, repo)
                    if (found := read(path)) is not None
                ),
                None,
            )
            if text is None:
                detail = f"the contract names {dotted}, and there is no such module"
            else:
                path, body = text
                lines = [
                    ModelEnolaPlace(path=path, line=n, note=line.strip()[:160])
                    for n, line in enumerate(body.splitlines(), start=1)
                    if ref.class_name in _WORD.findall(line)
                ]
                evidence = tuple(lines[:_QUOTED_USES])
                detail = (
                    f"the contract names {dotted}, which that module does not define"
                )
                if lines:
                    reason = "the module mentions the name, for example as a re-export"
        yield ModelEnolaFinding(
            finding_type="CONTRACT_HANDLER_GONE",
            repo=repo.name,
            file_path=ref.contract,
            line=ref.line,
            symbol=ref.class_name,
            detail=detail,
            evidence=evidence,
            unknown_reason=reason,
        )


def _finding(
    kind: EnolaFindingType,
    symbol: GraphSymbol,
    repo: ModelEnolaRepo,
    detail: str,
    evidence: Iterable[Mention] = (),
    unknown: str | None = None,
) -> ModelEnolaFinding:
    return ModelEnolaFinding(
        finding_type=kind,
        repo=repo.name,
        file_path=symbol.path,
        line=symbol.line,
        symbol=symbol.short,
        detail=detail,
        evidence=_places(evidence),
        unknown_reason=unknown,
    )


def _is_node_wrapper(symbol: GraphSymbol) -> bool:
    """The class a node package declares at its root, found by place and not by name."""
    parts = symbol.path.split("/")
    return (
        symbol.short.startswith("Node")
        and parts[-1] in {"__init__.py", "node.py"}
        and parts[-2].startswith("node_")
    )


def absent_uses(
    graph: CodeGraph, repo: ModelEnolaRepo, mentions: Mentions
) -> Iterator[ModelEnolaFinding]:
    """Handlers no contract names, and code nothing or only tests reach."""
    named = {ref.target for ref in graph.handler_refs if ref.target}
    candidates: list[tuple[GraphSymbol, bool, bool]] = []
    for symbol in graph.symbols.values():
        if (
            symbol.kind not in {"function", "class"}
            or symbol.is_test
            or symbol.entered_by_framework
            or not symbol.path.startswith(repo.source_prefix)
            or symbol.name in named
            or symbol.short.startswith("__")
            or symbol.short == "main"
            or symbol.name.rpartition(".")[0] in graph.symbols
        ):
            continue
        users = graph.users_of(symbol.name)
        if any(not test for _, _, test in users):
            continue
        is_handler = symbol.short.startswith("Handler") and "/handlers/" in symbol.path
        candidates.append((symbol, is_handler, bool(users)))
    found = mentions({symbol.short for symbol, _, _ in candidates})
    for symbol, is_handler, by_tests in candidates:
        code, tests = _outside(symbol, found.get(symbol.short, ()))
        kind: EnolaFindingType
        if is_handler:
            kind = "HANDLER_WITHOUT_CONTRACT"
            detail = "no contract names this handler and no production code uses it"
        elif tests or by_tests:
            kind = "CODE_TESTS_ONLY"
            detail = f"only tests use this {symbol.kind}"
        else:
            kind = "CODE_UNREACHED"
            detail = f"nothing uses this {symbol.kind}"
        reason = None
        if code:
            reason = (
                "code or settings mention the name and the graph has no edge for it"
            )
        elif _is_node_wrapper(symbol):
            reason = "a node package's class can be loaded by its place, not its name"
        if reason:
            yield _finding(kind, symbol, repo, detail, code, reason)
        else:
            yield _finding(kind, symbol, repo, detail, tests)


def settle_against_users(
    claims: Iterable[ModelEnolaFinding], elsewhere: Mentions
) -> Iterator[ModelEnolaFinding]:
    """A claim of no use is unknown once another repository mentions the name."""
    held = list(claims)
    found = elsewhere({c.symbol for c in held if c.unknown_reason is None})
    for claim in held:
        users = found.get(claim.symbol, ()) if claim.unknown_reason is None else ()
        if users:
            yield claim.model_copy(
                update={
                    "evidence": _places(users),
                    "unknown_reason": "another repository mentions the name",
                }
            )
        else:
            yield claim


def untested_handlers(
    graph: CodeGraph, repo: ModelEnolaRepo, mentions: Mentions
) -> Iterator[ModelEnolaFinding]:
    """Contract, handler, tests: the handlers a contract runs that no test reaches."""
    reached = reached_by_tests(graph)
    contracts: dict[str, str] = {}
    for ref in graph.handler_refs:
        if ref.target and not is_test_path(ref.contract):
            contracts.setdefault(ref.target, ref.contract)
    missing = [
        (graph.symbols[target], contract)
        for target, contract in contracts.items()
        if target in graph.symbols
        and not is_test_path(graph.symbols[target].path)
        and reached.isdisjoint(graph.with_members(target))
    ]

    def words(symbol: GraphSymbol, contract: str) -> tuple[str, str, str]:
        module = symbol.path.removesuffix(".py").rpartition("/")[2]
        return symbol.short, contract.split("/")[-2], module

    found = mentions({word for pair in missing for word in words(*pair)})
    for symbol, contract in missing:
        tests = [
            m
            for word in words(symbol, contract)
            for m in found.get(word, ())
            if is_test_path(m.path) and m.path.endswith(".py")
        ]
        yield _finding(
            "HANDLER_WITHOUT_TEST",
            symbol,
            repo,
            f"{contract} runs this handler and no test reaches it",
            tests,
            "a test mentions the handler, its module or its node" if tests else None,
        )


def dispatch_targets(
    graph: CodeGraph, repo: ModelEnolaRepo
) -> Iterator[ModelEnolaFinding]:
    """Dispatch table entries with no known target. The graph cannot settle these."""
    for entry in graph.dispatch_unknown:
        if is_test_path(entry.path):
            continue
        yield ModelEnolaFinding(
            finding_type="DISPATCH_TARGET_UNKNOWN",
            repo=repo.name,
            file_path=entry.path,
            line=entry.line,
            symbol=entry.registry,
            detail=f"key {entry.key} runs {entry.value[:200]}, which has no known target",
            unknown_reason="the entry is not a plain reference to a known callable",
        )
