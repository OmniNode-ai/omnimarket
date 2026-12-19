# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Canonical compute entry point; the handler owns the usage rules."""

from omnimarket.nodes.node_harness_usage_receipt_compute.handlers.handler_harness_usage_receipt import (
    HandlerHarnessUsageReceipt,
)


class NodeHarnessUsageReceiptCompute(HandlerHarnessUsageReceipt):
    """Turn a harness usage block into a receipt with cache tokens kept apart."""
