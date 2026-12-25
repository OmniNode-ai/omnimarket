# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23413 AC63: omnimarket reads the default hook mask through its own
constant, never an underscore name from omnibase_core, and the constant equals
core's default mask."""

from __future__ import annotations

import ast
from pathlib import Path

from omnibase_core.enums import enum_hook_bit

from omnimarket.handlers import delegation_hook_switch

_SRC = Path(__file__).resolve().parents[3] / "src" / "omnimarket"
_MODULE = "omnibase_core.enums.enum_hook_bit"


def _underscore_imports(root: Path) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == _MODULE:
                found.extend(
                    f"{path.relative_to(root)}: {alias.name}"
                    for alias in node.names
                    if alias.name.startswith("_")
                )
    return found


def test_no_underscore_name_is_imported_from_core_hook_bits() -> None:
    assert _underscore_imports(_SRC) == []


def test_the_scan_sees_a_planted_underscore_import(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text(f"from {_MODULE} import _DEFAULT_MASK\n")
    assert _underscore_imports(tmp_path) == ["planted.py: _DEFAULT_MASK"]


def test_the_default_mask_equals_cores() -> None:
    core_default = vars(enum_hook_bit)["_DEFAULT_MASK"]
    assert core_default == delegation_hook_switch.DEFAULT_HOOK_MASK
