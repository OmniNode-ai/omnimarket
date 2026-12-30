# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The places a plan cites, judged against the graph facts of two commits.

A cited place is mapped to symbols at the read commit and each symbol is compared
with the same name at the tip by the graph's body hash. What cannot be mapped or
compared is ``unknown`` with the reason, never ``unchanged``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from omnimarket.nodes.node_plan_audit_compute.models.model_plan_audit_compute_result import (
    ModelCitedPlaceResult,
)
from omnimarket.nodes.node_plan_audit_compute.models.model_plan_code_facts import (
    ModelPlanCodeFacts,
    ModelPlanGraphFact,
)

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s)>\]`]+", re.IGNORECASE)
_PATH_RE = re.compile(
    r"(?<![\w./-])"
    r"(?P<path>[\w./-]*\w\.(?:pyi|py|yaml|yml|toml|sh|tsx|ts|js|sql))(?![\w/-])"
    r"(?:::(?P<symbol>[A-Za-z_]\w*(?:(?:\.|::)[A-Za-z_]\w*)*)"
    r"|(?::|#L)(?P<start>\d+)(?:-L?(?P<end>\d+))?)?"
)
_BACKTICKED_RE = re.compile(r"`(?P<name>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?:\(\))?`")


class _Symbol(NamedTuple):
    name: str
    path: str
    line: int
    end_line: int
    body_hash: str

    @property
    def dotted(self) -> str:
        """The name inside its file: ``Price.total``."""
        return self.name.rsplit("/", 1)[-1].partition(".")[2]

    def is_called(self, name: str) -> bool:
        return self.dotted == name or self.dotted.endswith(f".{name}")


class _Mapped(NamedTuple):
    symbols: tuple[_Symbol, ...]
    reason: str = ""


def _symbols(facts: Iterable[ModelPlanGraphFact]) -> list[_Symbol]:
    return [
        _Symbol(
            name=fact.name,
            path=fact.file,
            line=fact.line or 1,
            end_line=fact.end_line or fact.line or 1,
            body_hash=str(fact.props.get("body_hash") or ""),
        )
        for fact in facts
        if fact.kind == "symbol"
    ]


def _in_lines(symbols: list[_Symbol], start: int, end: int) -> tuple[_Symbol, ...]:
    """The smallest symbol holding the range, else the outermost ones it touches."""
    holding = [s for s in symbols if s.line <= start and end <= s.end_line]
    if holding:
        return (min(holding, key=lambda s: s.end_line - s.line),)
    touched = [s for s in symbols if s.line <= end and start <= s.end_line]
    return tuple(
        s
        for s in touched
        if not any(s.name.startswith(f"{outer.name}.") for outer in touched)
    )


def _map_path(match: re.Match[str], by_path: Mapping[str, list[_Symbol]]) -> _Mapped:
    cited = match["path"].removeprefix("./")
    paths = (
        [cited]
        if cited in by_path
        else [path for path in by_path if path.endswith(f"/{cited}")]
    )
    if len(paths) != 1:
        return _Mapped(
            (), f"{len(paths)} files with symbols at the read commit match {cited}"
        )
    symbols = by_path[paths[0]]
    if match["symbol"]:
        name = match["symbol"].replace("::", ".")
        named = tuple(s for s in symbols if s.is_called(name))
        if len(named) != 1:
            return _Mapped((), f"{len(named)} symbols in the file are called {name}")
        return _Mapped(named)
    if match["start"]:
        start = int(match["start"])
        found = _in_lines(symbols, start, int(match["end"] or start))
        return _Mapped(found, "" if found else "no symbol holds the cited lines")
    return _Mapped((), "the place names no symbol and no line")


def _cited(text: str, symbols: list[_Symbol]) -> Iterable[tuple[str, _Mapped]]:
    """Each cited place, in order of kind then appearance, with its symbols."""
    by_path: dict[str, list[_Symbol]] = defaultdict(list)
    for symbol in symbols:
        by_path[symbol.path].append(symbol)
    text = _URL_RE.sub(" ", text)
    for match in _PATH_RE.finditer(text):
        yield match[0], _map_path(match, by_path)
    for match in _BACKTICKED_RE.finditer(text):
        # A path is not a name: it has its own reading above.
        if _PATH_RE.fullmatch(match["name"]):
            continue
        named = tuple(s for s in symbols if s.is_called(match["name"]))
        if len(named) == 1:
            yield match["name"], _Mapped(named)
        elif named:
            yield (
                match["name"],
                _Mapped((), f"{len(named)} symbols are called {match['name']}"),
            )


def _judge(
    citation: str, symbol: _Symbol, tip: Mapping[str, set[str]]
) -> ModelCitedPlaceResult:
    hashes = tip.get(symbol.name)
    if hashes is None:
        return ModelCitedPlaceResult(
            citation=citation, status="gone", symbol=symbol.name
        )
    if not symbol.body_hash or "" in hashes:
        return ModelCitedPlaceResult(
            citation=citation,
            status="unknown",
            reason=f"the graph gives no body hash for {symbol.name}",
        )
    return ModelCitedPlaceResult(
        citation=citation,
        status="unchanged" if symbol.body_hash in hashes else "changed",
        symbol=symbol.name,
    )


def judge_cited_code(
    text: str, facts: ModelPlanCodeFacts
) -> list[ModelCitedPlaceResult]:
    """One result per cited place and symbol; an unmapped place is ``unknown``."""
    tip: dict[str, set[str]] = defaultdict(set)
    for symbol in _symbols(facts.tip):
        tip[symbol.name].add(symbol.body_hash)
    results: dict[tuple[str, str], ModelCitedPlaceResult] = {}
    for citation, mapped in _cited(text, _symbols(facts.read_commit)):
        if not mapped.symbols:
            results[(citation, "")] = ModelCitedPlaceResult(
                citation=citation, status="unknown", reason=mapped.reason
            )
        for symbol in mapped.symbols:
            results[(citation, symbol.name)] = _judge(citation, symbol, tip)
    return list(results.values())
