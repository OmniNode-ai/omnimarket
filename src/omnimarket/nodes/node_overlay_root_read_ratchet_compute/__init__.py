# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_overlay_root_read_ratchet_compute — refuses a new source file that reads an overlay root (OMN-27463)."""

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
)


class NodeOverlayRootReadRatchetCompute(HandlerOverlayRootReadRatchet):
    """ONEX entry-point wrapper for HandlerOverlayRootReadRatchet."""


__all__ = ["HandlerOverlayRootReadRatchet", "NodeOverlayRootReadRatchetCompute"]
