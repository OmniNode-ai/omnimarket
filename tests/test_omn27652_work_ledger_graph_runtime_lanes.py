# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27652 -- the work ledger graph nodes run on the profile that serves the ledger.

The point-query node declares ``runtime_profiles: [main]``. The graph query
node named only ``effects``, so the dev ledger-query runtime, which runs the
``main`` profile, could never attach it: a read of that runtime's log on
2026-12-19 showed no graph line and its node selection names only the point
query node. Both graph contracts declare ``main``, the profile the point-query
node reads. The query node is an effect that consumes a command, so it also
keeps ``effects``, as every such node must.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
REFERENCE = "node_work_ledger_query_effect"
GRAPH_NODES = (
    "node_work_ledger_graph_query_effect",
    "node_work_ledger_graph_compute",
)


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((NODES / node / "contract.yaml").read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _profiles(contract: dict[str, Any]) -> list[str]:
    declared = contract.get("runtime_profiles")
    if declared is None:
        declared = (contract.get("descriptor") or {}).get("runtime_profiles", [])
    return list(declared)


@pytest.mark.parametrize("node", GRAPH_NODES)
def test_graph_node_runs_on_the_main_profile(node: str) -> None:
    assert "main" in _profiles(_contract(node))
    assert _profiles(_contract(REFERENCE)) == ["main"]


def test_graph_query_effect_keeps_the_effects_profile() -> None:
    assert "effects" in _profiles(_contract("node_work_ledger_graph_query_effect"))
