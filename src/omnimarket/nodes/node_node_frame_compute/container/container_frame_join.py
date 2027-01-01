# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFrameJoin`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_join import (
    HandlerNodeFrameJoin,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_join import (
    ProtocolFrameJoin,
)

FRAME_JOIN: Final[ProtocolFrameJoin] = HandlerNodeFrameJoin()
