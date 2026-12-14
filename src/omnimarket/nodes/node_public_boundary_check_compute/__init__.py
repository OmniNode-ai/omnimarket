# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_public_boundary_check_compute — this public repository takes no new lab machinery and no lab host name (OMN-27154)."""

from omnimarket.nodes.node_public_boundary_check_compute.handlers.handler_public_boundary_check import (
    HandlerPublicBoundaryCheck,
)


class NodePublicBoundaryCheckCompute(HandlerPublicBoundaryCheck):
    """ONEX entry-point wrapper for HandlerPublicBoundaryCheck."""


__all__ = ["HandlerPublicBoundaryCheck", "NodePublicBoundaryCheckCompute"]
