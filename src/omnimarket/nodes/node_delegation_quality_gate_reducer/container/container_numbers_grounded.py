# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolNumbersGrounded`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_numbers_grounded import (
    HandlerNumbersGrounded,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.protocols.protocol_numbers_grounded import (
    ProtocolNumbersGrounded,
)

NUMBERS_GROUNDED: Final[ProtocolNumbersGrounded] = HandlerNumbersGrounded()
