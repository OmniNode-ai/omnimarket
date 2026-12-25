# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Canonical compute entry point; all decisions are owned by the handler."""

from omnimarket.nodes.node_swarm_custody_compute.handlers.handler_swarm_custody import (
    HandlerSwarmCustody,
)


class NodeSwarmCustodyCompute(HandlerSwarmCustody):
    """Admit a swarm's agents by parent and its tokens only when they narrow."""
