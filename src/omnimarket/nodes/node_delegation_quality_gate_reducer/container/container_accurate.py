# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolAccurate`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_accurate import (
    HandlerAccurate,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.protocols.protocol_accurate import (
    ProtocolAccurate,
)

ACCURATE: Final[ProtocolAccurate] = HandlerAccurate()
