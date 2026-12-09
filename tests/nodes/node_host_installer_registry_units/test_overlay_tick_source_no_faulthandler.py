"""The overlay store tick source never names the faulthandler module (OMN-24839).

This file imports nothing from omnimarket: it reads the tick source as text, so
a hosted control can judge it at a tree where the package is not importable.
"""

from __future__ import annotations

import ast
from pathlib import Path

TICK_SOURCE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_overlay_store_read_effect"
    / "runtime_overlay_store_tick.py"
)


def test_the_tick_source_does_not_use_faulthandler() -> None:
    tree = ast.parse(TICK_SOURCE.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Name):
            names.add(node.id)
    assert "faulthandler" not in names
    assert "dump_traceback_later" not in names
