# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local binding for the versioned compute layout profile."""

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_profile import (
    HandlerNodeFrameProfile,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_profile import (
    ProtocolFrameProfile,
)

PROFILE: Final[ProtocolFrameProfile] = HandlerNodeFrameProfile()
