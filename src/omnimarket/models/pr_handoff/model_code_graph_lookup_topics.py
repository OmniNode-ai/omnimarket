# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract-backed topics of the impact step's code graph lookups (OMN-21877).

The handoff orchestrator's contract.yaml is the one place the topics are declared;
node_code_graph_effect declares the peer side. Nothing here holds a topic string.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.contract_topics import contract_topic

_CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "nodes"
    / "node_pr_handoff_orchestrator"
    / "contract.yaml"
)

CODE_GRAPH_LOOKUP_REQUESTED_TOPIC_V1 = contract_topic(
    _CONTRACT, "publish_topics", "code-graph-lookup-requested.v1"
)
CODE_GRAPH_LOOKUP_ANSWERED_TOPIC_V1 = contract_topic(
    _CONTRACT, "subscribe_topics", "code-graph-lookup-answered.v1"
)

__all__: list[str] = [
    "CODE_GRAPH_LOOKUP_ANSWERED_TOPIC_V1",
    "CODE_GRAPH_LOOKUP_REQUESTED_TOPIC_V1",
]
