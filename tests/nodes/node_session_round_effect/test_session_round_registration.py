# SPDX-License-Identifier: MIT
"""The round node is a registered onex.nodes entry point the rendered module resolves to."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_NODE = "node_session_round_effect"


def test_round_node_is_registered_as_an_entry_point() -> None:
    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    entries = pyproject["project"]["entry-points"]["onex.nodes"]
    assert entries.get(_NODE) == f"omnimarket.nodes.{_NODE}"
    assert (_ROOT / "src" / "omnimarket" / "nodes" / _NODE / "contract.yaml").is_file()
    importlib.import_module(entries[_NODE])
