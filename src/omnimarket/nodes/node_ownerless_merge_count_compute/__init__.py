# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ownerless_merge_count_compute."""

from omnimarket.nodes.node_ownerless_merge_count_compute.handlers.handler_ownerless_merge_count_compute import (
    HandlerOwnerlessMergeCountCompute,
)

__all__ = ["HandlerOwnerlessMergeCountCompute", "NodeOwnerlessMergeCountCompute"]


class NodeOwnerlessMergeCountCompute(HandlerOwnerlessMergeCountCompute):
    """ONEX entry-point wrapper for HandlerOwnerlessMergeCountCompute."""
