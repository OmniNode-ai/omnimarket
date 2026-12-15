# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing strict slot: the update slot of a strict base, its record for the next tick and the release of deferred updates."""

from omnimarket.nodes.node_pr_landing_strict_slot_effect.handlers.handler_pr_landing_strict_slot import (
    HandlerPrLandingStrictSlot,
    plan_strict_slot,
)


class NodePrLandingStrictSlotEffect(HandlerPrLandingStrictSlot):
    """ONEX entry-point wrapper for HandlerPrLandingStrictSlot."""


__all__ = [
    "HandlerPrLandingStrictSlot",
    "NodePrLandingStrictSlotEffect",
    "plan_strict_slot",
]
