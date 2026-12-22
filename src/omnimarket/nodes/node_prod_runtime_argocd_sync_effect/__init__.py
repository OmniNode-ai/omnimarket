# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate, then sync, production's runtime Argo CD application (OMN-20068)."""

from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.handlers import (
    HandlerProdRuntimeArgocdSync,
)


class NodeProdRuntimeArgocdSyncEffect(HandlerProdRuntimeArgocdSync):
    """ONEX entry point."""


__all__ = ["HandlerProdRuntimeArgocdSync", "NodeProdRuntimeArgocdSyncEffect"]
