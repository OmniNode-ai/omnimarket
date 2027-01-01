# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFrameSwift`` in this process, and the text rule it shares."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_swift import (
    HandlerNodeFrameSwift,
    swift_literal,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_swift import (
    ProtocolFrameSwift,
)

FRAME_SWIFT: Final[ProtocolFrameSwift] = HandlerNodeFrameSwift()

__all__ = ["FRAME_SWIFT", "swift_literal"]
