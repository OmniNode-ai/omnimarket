# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's handler of the agent message topic: one delivery in, the row it writes out.

The mapping itself is ``AgentMessageProjector``; this handler takes the container, the one constructor the runtime
resolver and the handler-DI gate accept, and runs the projector for each delivery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from omnimarket.nodes.node_projection_agent_message.models import (
    ModelAgentMessageDelivery,
    ModelAgentMessageRow,
)
from omnimarket.nodes.node_projection_agent_message.projector_agent_message import (
    CONTROL_KINDS,
    MAX_EXCERPT_CHARS,
    AgentMessageProjector,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class HandlerProjectionAgentMessage:
    """Validate one delivery and return its row."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelAgentMessageDelivery) -> ModelAgentMessageRow:
        return AgentMessageProjector().handle(request)


__all__ = ["CONTROL_KINDS", "MAX_EXCERPT_CHARS", "HandlerProjectionAgentMessage"]
