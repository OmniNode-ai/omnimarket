# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative cleanup unit liveness effect: all behaviour is in the contract and its handler."""

from omnibase_core.nodes.node_effect import NodeEffect

from omnimarket.nodes.node_cleanup_unit_liveness_effect.handlers.handler_cleanup_unit_liveness import (
    HandlerCleanupUnitLiveness,
)

__all__ = ["HandlerCleanupUnitLiveness", "NodeCleanupUnitLivenessEffect"]


class NodeCleanupUnitLivenessEffect(NodeEffect):
    """Read the systemd cleanup units and name every dead one; changes no unit."""
