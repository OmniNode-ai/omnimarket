# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Red check repair orchestrator node."""

from __future__ import annotations

from omnimarket.nodes.node_red_check_repair_orchestrator.handlers.handler_red_check_repair_orchestrator import (
    HandlerRedCheckRepairOrchestrator,
)


class NodeRedCheckRepairOrchestrator(HandlerRedCheckRepairOrchestrator):
    """Node wrapper for the red check repair orchestrator handler."""


__all__ = ["HandlerRedCheckRepairOrchestrator", "NodeRedCheckRepairOrchestrator"]
