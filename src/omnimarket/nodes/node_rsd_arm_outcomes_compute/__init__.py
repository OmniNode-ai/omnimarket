# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_arm_outcomes_compute: per-arm outcomes of the RSD adoption comparison (OMN-28005)."""

from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    HandlerRsdArmOutcomes,
)

__all__ = ["HandlerRsdArmOutcomes", "NodeRsdArmOutcomesCompute"]


class NodeRsdArmOutcomesCompute(HandlerRsdArmOutcomes):
    """ONEX entry-point wrapper for HandlerRsdArmOutcomes."""
