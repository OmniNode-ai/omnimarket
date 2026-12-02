# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every topic the orchestrator publishes has a consumer the dependency sweep can see (OMN-26721)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dependency_health_sweep.engine.contract_topology import (
    ContractTopologyParser,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[4] / "src" / "omnimarket" / "nodes"
LEDGER_APPEND = "onex.cmd.omnimarket.work-ledger-append-requested.v1"


def test_orchestrator_publishes_the_ledger_append_topic() -> None:
    """Positive control: the no-orphan check below is vacuous unless the node publishes the topic."""
    contract = yaml.safe_load(
        (NODES / "node_lane_work_orchestrator" / "contract.yaml").read_text()
    )
    assert LEDGER_APPEND in contract["event_bus"]["publish_topics"]


def test_ledger_append_topic_is_not_an_orphan() -> None:
    graph = ContractTopologyParser().parse([NODES])
    assert LEDGER_APPEND not in graph.orphan_topics


def test_orphan_check_flags_a_published_topic_with_no_consumer(tmp_path: Path) -> None:
    """Known bad: the same publish with no declaration is an orphan, so the check bites."""
    node = tmp_path / "node_x"
    node.mkdir()
    (node / "contract.yaml").write_text(
        f"name: node_x\nevent_bus:\n  publish_topics:\n    - {LEDGER_APPEND}\n"
    )
    graph = ContractTopologyParser().parse([tmp_path])
    assert LEDGER_APPEND in graph.orphan_topics
