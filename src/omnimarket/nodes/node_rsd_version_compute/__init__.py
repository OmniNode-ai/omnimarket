# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_version_compute: the RSD version a ticket's last digit picks, and its launch lines (OMN-28202)."""

from omnimarket.nodes.node_rsd_version_compute.handlers.handler_rsd_version import (
    HandlerRsdVersion,
)

__all__ = ["HandlerRsdVersion", "NodeRsdVersionCompute"]


class NodeRsdVersionCompute(HandlerRsdVersion):
    """ONEX entry-point wrapper for HandlerRsdVersion."""
