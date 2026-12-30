# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolLocalTransportCause`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_local_transport_cause import (
    HandlerLocalTransportCause,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.protocols.protocol_local_transport_cause import (
    ProtocolLocalTransportCause,
)

LOCAL_TRANSPORT_CAUSE: Final[ProtocolLocalTransportCause] = HandlerLocalTransportCause()
