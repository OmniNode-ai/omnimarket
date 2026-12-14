# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ring host's receipt writer for a lab-wide overlay."""

from omnimarket.nodes.node_overlay_ring_receipt_effect.handlers import (
    HandlerOverlayRingReceiptWrite,
)


class NodeOverlayRingReceiptEffect(HandlerOverlayRingReceiptWrite):
    """ONEX entry point."""


__all__ = ["HandlerOverlayRingReceiptWrite", "NodeOverlayRingReceiptEffect"]
