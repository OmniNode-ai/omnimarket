# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolStatedLimit`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_stated_limit import (
    HandlerStatedLimit,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.protocols.protocol_stated_limit import (
    ProtocolStatedLimit,
)

STATED_LIMIT: Final[ProtocolStatedLimit] = HandlerStatedLimit()
