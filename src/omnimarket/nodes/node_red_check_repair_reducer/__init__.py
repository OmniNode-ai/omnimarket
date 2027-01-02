# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Red check repair reducer node."""

from __future__ import annotations

from omnimarket.nodes.node_red_check_repair_reducer.handlers.handler_red_check_repair_reducer import (
    HandlerRedCheckRepairReducer,
)


class NodeRedCheckRepairReducer(HandlerRedCheckRepairReducer):
    """Node wrapper for the red check repair reducer handler."""


__all__ = ["HandlerRedCheckRepairReducer", "NodeRedCheckRepairReducer"]
