# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_red_check_repair_step_effect: one step of a red check repair on the host (OMN-28946)."""

from omnimarket.nodes.node_red_check_repair_step_effect.handlers.handler_red_check_repair_step import (
    HandlerRedCheckRepairStep,
)

__all__ = ["HandlerRedCheckRepairStep", "NodeRedCheckRepairStepEffect"]


class NodeRedCheckRepairStepEffect(HandlerRedCheckRepairStep):
    """ONEX entry-point wrapper for HandlerRedCheckRepairStep."""
