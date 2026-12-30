# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolOpenProject`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_open_project_effect.handlers.handler_open_project import (
    HandlerOpenProject,
)
from omnimarket.nodes.node_open_project_effect.protocols.protocol_open_project import (
    ProtocolOpenProject,
)

OPEN_PROJECT: Final[ProtocolOpenProject] = HandlerOpenProject()
