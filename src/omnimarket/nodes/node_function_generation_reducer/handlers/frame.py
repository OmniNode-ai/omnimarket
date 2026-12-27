# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed frame a contract pins: its signatures are what the model is shown (OMN-28423).

The frame text comes with the run request, never from the contract, which holds only its sha256. Each signature
of the contract is compared with the frame's as syntax trees: order, keyword-only star, defaults and types.
A type name must also mean one type: the frame imports it once, from the module and symbol the assembled module does.
"""

from __future__ import annotations

import ast
import builtins
import hashlib

from omnimarket.models.function_generation import ModelGenerationContract
from omnimarket.nodes.node_function_generation_reducer.handlers.render import header


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _shape(node: ast.FunctionDef) -> tuple[str, str]:
    returns = ast.dump(node.returns) if node.returns else ""
    return ast.dump(node.args), returns


def _bindings(source: str) -> dict[str, list[tuple[str, str]]]:
    """What binds each name of a module: (module, symbol) of an import, else two empty texts."""
    found: dict[str, list[tuple[str, str]]] = {}
    queue: list[ast.AST] = [ast.parse(source)]
    while queue:
        node = queue.pop()
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                target = (alias.name if alias.asname else top, "")
                found.setdefault(alias.asname or top, []).append(target)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                name = alias.asname or alias.name
                found.setdefault(name, []).append((module, alias.name))
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            found.setdefault(node.name, []).append(("", ""))
        else:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                found.setdefault(node.id, []).append(("", ""))
            queue.extend(ast.iter_child_nodes(node))
    return found


def _two_types(
    stated: ast.FunctionDef,
    frame: dict[str, list[tuple[str, str]]],
    assembled: dict[str, list[tuple[str, str]]],
) -> str:
    """The first type name of a signature the frame and the assembled module may read differently."""
    annotations = [a.annotation for a in (*stated.args.args, *stated.args.kwonlyargs)]
    for annotation in (*annotations, stated.returns):
        if annotation is None:
            continue
        for node in ast.walk(annotation):
            if not isinstance(node, ast.Name):
                continue
            # A builtin means itself only while nothing in either module binds its name.
            rebound = node.id in frame or node.id in assembled or "*" in frame
            if hasattr(builtins, node.id) and not rebound:
                continue
            bound = frame.get(node.id, [])
            if len(bound) != 1 or bound != assembled.get(node.id) or "*" in frame:
                return node.id
    return ""


def refusal(contract: ModelGenerationContract, frame_source: str) -> tuple[str, str]:
    """The function and the reason the frame is refused for, or two empty texts."""
    if not contract.frame_digest:
        return "", "the contract pins no frame: its signatures cannot be checked"
    if digest_of(frame_source) != contract.frame_digest:
        return "", "the frame of the request is not the frame the contract pins"
    try:
        body = ast.parse(frame_source).body
    except SyntaxError as exc:
        return "", f"the frame does not parse: {exc}"
    frame, assembled = _bindings(frame_source), _bindings(header(contract))
    if twice := sorted(n for n, targets in assembled.items() if len(set(targets)) > 1):
        return next(iter(contract.functions())), (
            f"the import lines bind {twice[0]} to two different symbols"
        )
    for name, spec in contract.functions().items():
        found = [
            n
            for n in body
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name
        ]
        if len(found) != 1:
            return name, f"the frame defines {name} {len(found)} times, not once"
        node = found[0]
        if (
            not isinstance(node, ast.FunctionDef)
            or node.decorator_list
            or node.type_params
        ):
            return name, (
                f"{name} is async, decorated or has a type parameter list in the "
                "frame: a form the contract cannot state"
            )
        if len(frame[name]) != 1:
            return name, (
                f"{name} is bound again in the frame: a form the contract cannot state"
            )
        stated = ast.parse(f"{spec.signature()}\n    pass").body[0]
        assert isinstance(stated, ast.FunctionDef)
        if _shape(node) != _shape(stated):
            returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            return name, (
                f"the signature of {name} differs: the frame has "
                f"({ast.unparse(node.args)}){returns}, the contract states "
                f"`{spec.signature()}`"
            )
        if other := _two_types(stated, frame, assembled):
            return name, (
                f"{other} in the signature of {name} is not one type: the frame must "
                "bind it once, by the import the assembled module uses"
            )
    return "", ""
