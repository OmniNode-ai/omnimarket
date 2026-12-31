# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_delivery_orchestrator: one-pass delivery decision, no topics (OMN-26706)."""

from omnimarket.nodes.node_rsd_delivery_orchestrator.handlers.handler_rsd_delivery_orchestrator import (
    HandlerRsdDeliveryOrchestrator,
)

__all__ = ["HandlerRsdDeliveryOrchestrator", "NodeRsdDeliveryOrchestrator"]


class NodeRsdDeliveryOrchestrator(HandlerRsdDeliveryOrchestrator):
    """ONEX entry-point wrapper for HandlerRsdDeliveryOrchestrator."""
