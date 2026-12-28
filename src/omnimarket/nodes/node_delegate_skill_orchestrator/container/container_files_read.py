# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFilesRead`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_files_read import (
    HandlerFilesRead,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.protocols.protocol_files_read import (
    ProtocolFilesRead,
)

FILES_READ: Final[ProtocolFilesRead] = HandlerFilesRead()
