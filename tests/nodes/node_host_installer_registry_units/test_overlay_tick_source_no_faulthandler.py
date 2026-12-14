"""The overlay store tick source never names the faulthandler module (OMN-24839).

This file imports nothing from omnimarket: it reads the tick source as text, so
a hosted control can judge it at a tree where the package is not importable.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

_TICK_RELATIVE = Path(
    "src/omnimarket/nodes/node_overlay_store_read_effect/runtime_overlay_store_tick.py"
)


def _tick_source() -> Path:
    """Find the tick source from the test file as placed, then from the cwd.

    A hosted control may place this file by link or copy, so the path is never
    resolved through links and the working tree is the second place to look.
    """
    starts = [Path(os.path.abspath(__file__)), Path.cwd()]
    for start in starts:
        for parent in (start, *start.parents):
            candidate = parent / _TICK_RELATIVE
            if candidate.is_file():
                return candidate
    raise AssertionError(f"tick source {_TICK_RELATIVE} not found from {starts}")


def test_the_tick_source_does_not_use_faulthandler() -> None:
    tree = ast.parse(_tick_source().read_text(encoding="utf-8"))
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
