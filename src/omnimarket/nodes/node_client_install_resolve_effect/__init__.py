# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_client_install_resolve_effect: unpinned pip and pipx must select the candidate wheel (OMN-27909)."""

from omnimarket.nodes.node_client_install_resolve_effect.handlers.handler_client_install_resolve import (
    HandlerClientInstallResolve,
)

__all__ = ["HandlerClientInstallResolve", "NodeClientInstallResolveEffect"]


class NodeClientInstallResolveEffect(HandlerClientInstallResolve):
    """ONEX entry-point wrapper for HandlerClientInstallResolve."""
