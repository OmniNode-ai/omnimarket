# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_arm_facts_compute: the merge and reopen facts the RSD arm comparison reads (OMN-28005, the plan's T3 and T4)."""

from omnimarket.nodes.node_rsd_arm_facts_compute.handlers.handler_rsd_arm_facts import (
    HandlerRsdArmFacts,
)

__all__ = ["HandlerRsdArmFacts", "NodeRsdArmFactsCompute"]


class NodeRsdArmFactsCompute(HandlerRsdArmFacts):
    """ONEX entry-point wrapper for HandlerRsdArmFacts."""
