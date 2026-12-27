# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed frame a contract pins: its signatures are what the model is shown (OMN-28423).

The frame text comes with the run request, never from the contract, which holds only its sha256. Each signature
of the contract is compared with the frame's as syntax trees: order, keyword-only star, defaults and types.
"""

from __future__ import annotations

import ast
import hashlib

from omnimarket.models.function_generation import ModelGenerationContract


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _shape(node: ast.FunctionDef) -> tuple[str, str]:
    returns = ast.dump(node.returns) if node.returns else ""
    return ast.dump(node.args), returns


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
    for name, spec in contract.functions().items():
        found = [
            n
            for n in body
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name
        ]
        if len(found) != 1:
            return name, f"the frame defines {name} {len(found)} times, not once"
        node = found[0]
        if not isinstance(node, ast.FunctionDef) or node.decorator_list:
            return (
                name,
                f"{name} is async or decorated in the frame: a form the contract cannot state",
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
    return "", ""
