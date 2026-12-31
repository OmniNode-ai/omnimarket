# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation gate lane check effect node (OMN-25384)."""

from omnimarket.nodes.node_delegation_gate_lane_check_effect.handlers.handler_delegation_gate_lane_check import (
    HandlerDelegationGateLaneCheck,
)


class NodeDelegationGateLaneCheckEffect(HandlerDelegationGateLaneCheck):
    """ONEX entrypoint refusing a delegation nightly that lets stability gate dev."""


__all__ = ["HandlerDelegationGateLaneCheck", "NodeDelegationGateLaneCheckEffect"]
