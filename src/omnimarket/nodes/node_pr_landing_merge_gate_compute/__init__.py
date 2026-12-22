# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR landing merge gate compute: whether one merge candidate of a tick goes to the merge write (OMN-27676).

``HandlerPrLandingMergeGate.handle(ModelLandingMergeGateRequest) -> ModelLandingMergeGateResult`` (definition-B).
"""

from omnimarket.nodes.node_pr_landing_merge_gate_compute.handlers.handler_pr_landing_merge_gate import (
    HandlerPrLandingMergeGate,
)


class NodePrLandingMergeGateCompute(HandlerPrLandingMergeGate):
    """ONEX entry-point wrapper for HandlerPrLandingMergeGate."""


__all__ = ["HandlerPrLandingMergeGate", "NodePrLandingMergeGateCompute"]
