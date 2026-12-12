# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Overlay root read ratchet compute (OMN-27463): the source files that read an overlay root against a shrink-only baseline.

``HandlerOverlayRootReadRatchet.handle(ModelOverlayRootReadRatchetRequest) -> ModelOverlayRootReadRatchetVerdict``. Reads the source tree and the baseline files.
"""

from omnimarket.nodes.node_overlay_root_read_ratchet_effect.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
)


class NodeOverlayRootReadRatchetEffect(HandlerOverlayRootReadRatchet):
    """ONEX entry-point wrapper for HandlerOverlayRootReadRatchet."""


__all__ = ["HandlerOverlayRootReadRatchet", "NodeOverlayRootReadRatchetEffect"]
