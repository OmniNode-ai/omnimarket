# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Valkey applier protocol holds no bare ``...`` method body (OMN-24052).

CodeQL's "Statement has no effect" rule flags a function whose whole body is a bare ``...``; the code-scanning check
named CodeQL failed on omnimarket#7206 for that idiom. A docstring is the body instead. Checked on the source so a
later edit cannot bring it back.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CODEQL_CLEAN_FILES = (
    "src/omnimarket/nodes/node_settings_store_provision_effect/protocols/protocol_valkey_acl_applier.py",
)


def bare_ellipsis_bodies(source: str) -> list[str]:
    """Name each function whose whole body is a bare Ellipsis."""
    findings: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                len(body) == 1
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and body[0].value.value is Ellipsis
            ):
                findings.append(f"line {node.lineno}: {node.name} body is a bare ...")
    return findings


def test_control_a_bare_ellipsis_body_is_found() -> None:
    bad = "class P:\n    async def f(self) -> int: ...\n"
    assert bare_ellipsis_bodies(bad) == ["line 2: f body is a bare ..."]


def test_control_a_docstring_body_is_clean() -> None:
    good = 'class P:\n    async def f(self) -> int:\n        """Return one."""\n'
    assert bare_ellipsis_bodies(good) == []


@pytest.mark.parametrize("relative", CODEQL_CLEAN_FILES)
def test_error_the_protocol_holds_no_bare_ellipsis_body(relative: str) -> None:
    source = (REPO_ROOT / relative).read_text(encoding="utf-8")
    assert bare_ellipsis_bodies(source) == []
