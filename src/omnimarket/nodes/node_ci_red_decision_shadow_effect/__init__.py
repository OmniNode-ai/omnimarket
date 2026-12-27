# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ci_red_decision_shadow_effect: ask the red-check decision model in shadow; nothing acts on the answer."""

from omnimarket.nodes.node_ci_red_decision_shadow_effect.handlers.handler_ci_red_decision_shadow import (
    HandlerCiRedDecisionShadow,
)


class NodeCiRedDecisionShadowEffect(HandlerCiRedDecisionShadow):
    """ONEX entry-point wrapper for HandlerCiRedDecisionShadow."""


__all__ = ["HandlerCiRedDecisionShadow", "NodeCiRedDecisionShadowEffect"]
