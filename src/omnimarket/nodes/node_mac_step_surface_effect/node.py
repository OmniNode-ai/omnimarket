# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Node entry point for the Mac-step surface effect (OMN-27737)."""

from __future__ import annotations

from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)


class NodeMacStepSurfaceEffect(HandlerMacStepSurface):
    """ONEX entry-point wrapper for HandlerMacStepSurface."""


__all__ = ["NodeMacStepSurfaceEffect"]
