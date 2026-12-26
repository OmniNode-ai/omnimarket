# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Node shape ratchet (OMN-27106): a new node in the wrong shape is refused, and the list of old breaks only shrinks."""

from omnimarket.nodes.node_shape_ratchet_effect.handlers.handler_shape_ratchet import (
    HandlerShapeRatchet,
)


class NodeShapeRatchetEffect(HandlerShapeRatchet):
    """ONEX entry-point wrapper for HandlerShapeRatchet."""


__all__ = ["HandlerShapeRatchet", "NodeShapeRatchetEffect"]
