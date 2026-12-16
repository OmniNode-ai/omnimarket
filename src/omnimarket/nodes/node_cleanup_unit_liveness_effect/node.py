# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative cleanup unit liveness effect: all behaviour is in the contract and its handler."""

from omnibase_core.nodes.node_effect import NodeEffect


class NodeCleanupUnitLivenessEffect(NodeEffect):
    """Read the systemd cleanup units and name every dead one; changes no unit."""
