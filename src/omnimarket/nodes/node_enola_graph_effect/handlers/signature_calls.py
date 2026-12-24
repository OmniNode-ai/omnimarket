# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Do the calls the graph lists still fit a signature that changed?"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from typing import NamedTuple

from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    GraphSymbol,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_findings import ReadText
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaFinding,
    ModelEnolaPlace,
    ModelEnolaRepo,
)

_Function = ast.FunctionDef | ast.AsyncFunctionDef


class Signature(NamedTuple):
    positional: tuple[str, ...]
    positional_only: int
    required_positional: int
    keyword_only: tuple[str, ...]
    required_keyword: tuple[str, ...]
    takes_args: bool
    takes_kwargs: bool

    def text(self) -> str:
        shown = [
            name if at < self.required_positional else f"{name}=..."
            for at, name in enumerate(self.positional)
        ]
        shown += ["*args"] if self.takes_args else []
        shown += [
            name if name in self.required_keyword else f"{name}=..."
            for name in self.keyword_only
        ]
        shown += ["**kwargs"] if self.takes_kwargs else []
        return f"({', '.join(shown)})"


def _definition(text: str, symbol: GraphSymbol) -> tuple[_Function, bool] | None:
    """The function at the symbol's lines, and whether it takes self or cls."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    pending: list[tuple[ast.AST, bool]] = [(tree, False)]
    while pending:
        node, in_class = pending.pop()
        for child in ast.iter_child_nodes(node):
            if (
                isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                and child.name == symbol.short
                and symbol.line <= child.lineno <= symbol.end_line
            ):
                static = any(
                    isinstance(d, ast.Name) and d.id == "staticmethod"
                    for d in child.decorator_list
                )
                return child, in_class and not static
            pending.append((child, isinstance(child, ast.ClassDef)))
    return None


def signature_of(text: str, symbol: GraphSymbol) -> Signature | None:
    found = _definition(text, symbol)
    if found is None:
        return None
    function, bound = found
    spec = function.args
    names = [a.arg for a in (*spec.posonlyargs, *spec.args)]
    required = len(names) - len(spec.defaults)
    skip = 1 if bound and names else 0
    return Signature(
        positional=tuple(names[skip:]),
        positional_only=max(0, len(spec.posonlyargs) - skip),
        required_positional=max(0, required - skip),
        keyword_only=tuple(a.arg for a in spec.kwonlyargs),
        required_keyword=tuple(
            a.arg
            for a, default in zip(spec.kwonlyargs, spec.kw_defaults, strict=True)
            if default is None
        ),
        takes_args=spec.vararg is not None,
        takes_kwargs=spec.kwarg is not None,
    )


def misfit(call: ast.Call, signature: Signature) -> str | None:
    """Why the call cannot bind, "" when it does, None when a star hides arguments."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(
        k.arg is None for k in call.keywords
    ):
        return None
    given = [str(k.arg) for k in call.keywords]
    count = len(call.args)
    if count > len(signature.positional) and not signature.takes_args:
        return f"passes {count} positional arguments of {len(signature.positional)}"
    allowed = {
        *signature.positional[signature.positional_only :],
        *signature.keyword_only,
    }
    extra = [name for name in given if name not in allowed]
    if extra and not signature.takes_kwargs:
        return f"passes {', '.join(extra)}, which is not a parameter"
    twice = [name for name in given if name in signature.positional[:count]]
    if twice:
        return f"passes {', '.join(twice)} twice"
    missing = [
        name
        for name in signature.positional[count : signature.required_positional]
        if name not in given
    ] + [name for name in signature.required_keyword if name not in given]
    return f"does not pass {', '.join(missing)}" if missing else ""


def calls_to(text: str, name: str, first: int, last: int) -> Iterator[ast.Call]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and first <= node.lineno <= last:
            called = node.func
            leaf = (
                called.id
                if isinstance(called, ast.Name)
                else called.attr
                if isinstance(called, ast.Attribute)
                else ""
            )
            if leaf == name:
                yield node


def broken_callers(
    base: CodeGraph,
    head: CodeGraph,
    repo: ModelEnolaRepo,
    read_base: ReadText,
    read_head: ReadText,
) -> Iterator[ModelEnolaFinding]:
    """Callers at head that do not fit a signature changed since base."""
    told: set[tuple[str, int, str]] = set()
    for symbol in head.symbols.values():
        before = base.symbols.get(symbol.name)
        if (
            before is None
            or symbol.is_test
            or symbol.kind not in {"function", "method"}
            or before.body_hash == symbol.body_hash
        ):
            continue
        old_text, new_text = read_base(before.path), read_head(symbol.path)
        if old_text is None or new_text is None:
            continue
        old, new = signature_of(old_text, before), signature_of(new_text, symbol)
        if old is None or new is None or old == new:
            continue
        called, users = symbol.short, head.users_of(symbol.name)
        if called == "__init__":
            owner = symbol.name.rpartition(".")[0]
            called, users = owner.rpartition(".")[2], head.users_of(owner)
        for user, path, _ in users:
            text = read_head(path)
            if text is None:
                continue
            caller = head.symbols.get(user)
            first, last = (caller.line, caller.end_line) if caller else (1, 1 << 30)
            calls = list(calls_to(text, called, first, last))
            receivers = {ast.unparse(call.func) for call in calls}
            for call in calls:
                why = misfit(call, new)
                if why == "" or (path, call.lineno, called) in told:
                    continue
                told.add((path, call.lineno, called))
                unknown = None
                if why is None:
                    unknown = "a star argument hides what the call passes"
                elif len(receivers) > 1:
                    unknown = f"this caller calls {called} on more than one object"
                yield ModelEnolaFinding(
                    finding_type="SIGNATURE_BREAKS_CALLER",
                    repo=repo.name,
                    file_path=path,
                    line=call.lineno,
                    symbol=called,
                    detail=(
                        f"{called} went from {old.text()} to {new.text()}; this call "
                        f"{why or 'passes a star argument'}"
                    ),
                    evidence=(
                        ModelEnolaPlace(
                            path=symbol.path, line=symbol.line, note=new.text()[:160]
                        ),
                    ),
                    unknown_reason=unknown,
                )
