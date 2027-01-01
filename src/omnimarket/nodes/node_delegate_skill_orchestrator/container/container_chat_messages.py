# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The chat-messages handler the in-process dispatch port asks (OMN-28794)."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_chat_messages import (
    HandlerChatMessages,
)

CHAT_MESSAGES: Final[HandlerChatMessages] = HandlerChatMessages()
