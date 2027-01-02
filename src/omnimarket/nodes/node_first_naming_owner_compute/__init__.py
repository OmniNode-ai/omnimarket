# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_first_naming_owner_compute."""

from omnimarket.nodes.node_first_naming_owner_compute.handlers.handler_first_naming_owner_compute import (
    HandlerFirstNamingOwnerCompute,
)

__all__ = ["HandlerFirstNamingOwnerCompute", "NodeFirstNamingOwnerCompute"]


class NodeFirstNamingOwnerCompute(HandlerFirstNamingOwnerCompute):
    """ONEX entry-point wrapper for HandlerFirstNamingOwnerCompute."""
