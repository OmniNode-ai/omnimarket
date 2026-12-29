# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Repair a model's body for the strict type check without changing what it runs.

``type_repair.py <target.py> --annotate <name> <type>`` turns the one ``name = ...`` into ``name: type = ...``.
``type_repair.py <target.py> --cast <expression> <type>`` wraps the one lambda body that is ``expression``.

Both refuse unless the file, with its annotations and casts taken away, parses to what it parsed to before.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path


class _Untyped(ast.NodeTransformer):
    """The tree as it runs: an annotated assignment is an assignment and ``cast(T, x)`` is ``x``."""

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        self.generic_visit(node)
        if node.value is None:
            return node
        return ast.Assign(targets=[node.target], value=node.value)

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id == "cast":
            return node.args[1]
        return node


def _runs(text: str) -> str:
    tree = ast.parse(text)
    tree.body = [
        node
        for node in tree.body
        if not (isinstance(node, ast.ImportFrom) and node.module == "typing")
    ]
    return ast.dump(_Untyped().visit(tree))


def repair(text: str, mode: str, what: str, type_text: str) -> str:
    """The repaired text; SystemExit when there is not exactly one place or the meaning would change."""
    tree = ast.parse(text)
    if mode == "--annotate":
        found = [
            node.targets[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == what
        ]
    else:
        found = [
            node.body
            for node in ast.walk(tree)
            if isinstance(node, ast.Lambda) and ast.unparse(node.body) == what
        ]
    if len(found) != 1:
        raise SystemExit(f"refused: {len(found)} places for {what}")
    place = found[0]
    lines = text.splitlines(keepends=True)
    line = lines[place.lineno - 1]
    start, end = place.col_offset, place.end_col_offset
    new = (
        f"{what}: {type_text}" if mode == "--annotate" else f"cast({type_text}, {what})"
    )
    lines[place.lineno - 1] = line[:start] + new + line[end:]
    if mode == "--cast" and "from typing import cast\n" not in lines:
        after = next(
            node.end_lineno or node.lineno
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == "__future__"
        )
        lines.insert(after, "\nfrom typing import cast\n")
    out = "".join(lines)
    if _runs(out) != _runs(text):
        raise SystemExit("refused: the repair would change what runs")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in ("--annotate", "--cast"):
        sys.stderr.write(
            "refused: usage: type_repair.py <target.py> (--annotate | --cast) <what> <type>\n"
        )
        return 2
    target = Path(argv[0])
    target.write_text(
        repair(target.read_text(encoding="utf-8"), argv[1], argv[2], argv[3]),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
