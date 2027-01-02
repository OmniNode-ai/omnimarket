# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR sweep conclusion compute node."""

from omnimarket.nodes.node_pr_sweep_conclusion_compute.handlers.handler_pr_sweep_conclusion import (
    HandlerPrSweepConclusion,
)


class NodePrSweepConclusionCompute(HandlerPrSweepConclusion):
    """ONEX entrypoint: which changes of a merge round may be concluded as landed."""


__all__ = ["HandlerPrSweepConclusion", "NodePrSweepConclusionCompute"]
