# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing PR owner verdict compute node (OMN-27767)."""

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)


class NodeLandingPrOwnerVerdictCompute(HandlerLandingPrOwnerVerdict):
    """ONEX entrypoint for the landing PR owner verdict."""


__all__ = ["HandlerLandingPrOwnerVerdict", "NodeLandingPrOwnerVerdictCompute"]
