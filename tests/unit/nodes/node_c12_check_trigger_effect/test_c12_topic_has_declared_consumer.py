# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C12 command topic reads as consumed elsewhere to the dependency-health sweep (OMN-26963).

The consumer lives in another repository, so the contract must list the topic in
``externally_consumed_topics`` in the form the sweep reads (a plain topic string).
A mapping form is read as the string of the mapping and leaves the topic an orphan.
"""

from __future__ import annotations

from pathlib import Path

import omnimarket.nodes.node_c12_check_trigger_effect as node_pkg
from omnimarket.nodes.node_dependency_health_sweep.engine.contract_topology import (
    ContractTopologyParser,
)

_TOPIC = "onex.cmd.platform.c12-provider-catalogue-check.v1"


def _node_root() -> Path:
    return Path(node_pkg.__file__).parent


def test_c12_command_topic_is_not_an_orphan() -> None:
    graph = ContractTopologyParser().parse([_node_root()])
    assert _TOPIC not in graph.orphan_topics


def test_positive_control_undeclared_topic_is_an_orphan(tmp_path: Path) -> None:
    (tmp_path / "contract.yaml").write_text(
        "name: node_x\nevent_bus:\n  publish_topics:\n    - " + _TOPIC + "\n",
        encoding="utf-8",
    )
    assert ContractTopologyParser().parse([tmp_path]).orphan_topics == [_TOPIC]
