# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Active-work owner refresh effect (OMN-27723)."""

from omnimarket.nodes.node_active_work_owner_refresh_effect.handlers.handler_active_work_owner_refresh import (
    HandlerActiveWorkOwnerRefresh,
)


class NodeActiveWorkOwnerRefreshEffect(HandlerActiveWorkOwnerRefresh):
    """ONEX entrypoint for the active-work owner refresh."""


__all__ = ["NodeActiveWorkOwnerRefreshEffect"]
