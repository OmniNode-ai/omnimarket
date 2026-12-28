# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative effect shell; the contract owns routing and the time limit."""

from omnibase_core.nodes.node_effect import NodeEffect


class NodeRsdHandoverCheckEffect(NodeEffect):
    """Runs the hand-over check through its contract-bound handler."""
