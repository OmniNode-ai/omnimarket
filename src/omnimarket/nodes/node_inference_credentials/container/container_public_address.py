# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolPublicAddress`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_inference_credentials.handlers.handler_public_address import (
    HandlerPublicAddress,
)
from omnimarket.protocols.protocol_public_address import (
    ProtocolPublicAddress,
)

PUBLIC_ADDRESS: Final[ProtocolPublicAddress] = HandlerPublicAddress()
