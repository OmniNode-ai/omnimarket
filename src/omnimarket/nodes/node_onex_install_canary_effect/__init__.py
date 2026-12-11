# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_onex_install_canary_effect: the public install line, run for real in an empty customer home (OMN-25070)."""

from omnimarket.nodes.node_onex_install_canary_effect.handlers.handler_onex_install_canary import (
    HandlerOnexInstallCanary,
)

__all__ = ["HandlerOnexInstallCanary", "NodeOnexInstallCanaryEffect"]


class NodeOnexInstallCanaryEffect(HandlerOnexInstallCanary):
    """ONEX entry-point wrapper for HandlerOnexInstallCanary."""
