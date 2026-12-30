# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every name a contract command imports from this node resolves (OMN-28204).

A contract of an earlier ticket can run code of this node, and no other test or
evidence job of a change to the node runs that command.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_NODE = "omnimarket.nodes.node_rsd_handover_check_effect"
_IMPORT = re.compile(rf"\bfrom ({re.escape(_NODE)}[\w.]*) import (\w+(?:\s*,\s*\w+)*)")
_CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def _contract_imports() -> Iterator[tuple[str, str, str]]:
    """Each (contract, module, name) that an evidence command takes from this node."""
    for path in sorted(_CONTRACTS.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if _NODE not in text:
            continue
        for item in yaml.safe_load(text).get("dod_evidence") or []:
            for check in item.get("checks") or []:
                for found in _IMPORT.finditer(str(check.get("check_value"))):
                    for name in found[2].split(","):
                        yield path.name, found[1], name.strip()


def test_the_name_a_contract_imports_reads_the_launcher_of_a_test_command() -> None:
    change_parts = importlib.import_module(f"{_NODE}.services.change_parts")
    run = change_parts.pytest_run("uv run --no-project python -m pytest t.py")
    assert run.launcher == (
        "uv",
        "run",
        "--no-project",
        "python",
        "-m",
        "pytest",
    )
    assert change_parts.pytest_run("echo t.py") is None


def test_contract_commands_import_names_that_exist() -> None:
    imports = list(_contract_imports())
    assert imports, "no contract command imports from this node: the scan read nothing"
    missing = [
        f"{contract}: {module} has no {name}"
        for contract, module, name in imports
        if not hasattr(importlib.import_module(module), name)
    ]
    assert missing == []
