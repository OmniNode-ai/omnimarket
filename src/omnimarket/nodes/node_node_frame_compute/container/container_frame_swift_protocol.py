# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFrameSwiftProtocol`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_swift_protocol import (
    HandlerNodeFrameSwiftProtocol,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_swift_protocol import (
    ProtocolFrameSwiftProtocol,
)

FRAME_SWIFT_PROTOCOL: Final[ProtocolFrameSwiftProtocol] = (
    HandlerNodeFrameSwiftProtocol()
)

__all__ = ["FRAME_SWIFT_PROTOCOL"]
