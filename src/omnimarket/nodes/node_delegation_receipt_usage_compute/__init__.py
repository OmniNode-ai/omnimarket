# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation receipt usage compute node (OMN-27692)."""

from omnimarket.nodes.node_delegation_receipt_usage_compute.handlers.handler_delegation_receipt_usage import (
    HandlerDelegationReceiptUsage,
)


class NodeDelegationReceiptUsageCompute(HandlerDelegationReceiptUsage):
    """ONEX entrypoint: harness usage block -> four token fields and a total."""


__all__ = ["HandlerDelegationReceiptUsage", "NodeDelegationReceiptUsageCompute"]
