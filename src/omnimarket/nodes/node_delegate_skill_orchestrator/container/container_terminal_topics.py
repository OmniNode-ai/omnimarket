# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The terminal-topics handler the in-process dispatch port asks (OMN-28794).

The same composition shape as ``container_local_transport_cause`` (OMN-28736):
the port asks the singleton held here instead of reading its own contract.
"""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_terminal_topics import (
    HandlerTerminalTopics,
)

TERMINAL_TOPICS: Final[HandlerTerminalTopics] = HandlerTerminalTopics()
