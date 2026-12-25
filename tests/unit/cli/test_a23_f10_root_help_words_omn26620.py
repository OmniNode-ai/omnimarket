# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f10, item 7: this package's ``onex --help`` lines.

``onex --help`` prints the lines declared in ``[project.entry-points."onex.cli.help"]``.
A customer-path run found "Set up this machine for ONEX", "Manage the provider credentials
this machine resolves", "Sign out of OmniNode on this machine", "Manage this local ONEX
deployment" and "Manage ONEX capability plugins". Failure modes: a declared line or the
command's own help says "this machine" or "ONEX" (H1); a command loses its declared line,
which hides it from the root help (H2). test_onex_cli_help_table_omn26615 keeps the two equal.
"""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_NAMES = ("local", "logout", "plugins", "secret", "setup")
_NOT_CUSTOMER_WORDS = ("this machine", "ONEX")


def _declared() -> dict[str, str]:
    root = Path(__file__).resolve().parents[3]
    with (root / "pyproject.toml").open("rb") as handle:
        points = tomllib.load(handle)["project"]["entry-points"]
    declared = {}
    for name, reference in points["onex.cli.help"].items():
        module_name, attr = reference.split(":", 1)
        declared[name] = getattr(importlib.import_module(module_name), attr)
    return declared


@pytest.mark.parametrize("name", _NAMES)
def test_declared_help_line_is_in_customer_words(name: str) -> None:
    declared = _declared()
    assert name in declared, f"{name} lost its help line"
    line = declared[name]
    assert [w for w in _NOT_CUSTOMER_WORDS if w in line] == [], line
