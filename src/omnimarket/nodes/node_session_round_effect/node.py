# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative host-timer effect bound to HandlerSessionRound."""

from omnibase_core.nodes.node_effect import NodeEffect


class NodeSessionRoundEffect(NodeEffect):
    """Run a session round through the contract-bound handler."""
