# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Node entry point for the open Mac-step judge (OMN-19998)."""

from __future__ import annotations

from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)


class NodeMacStepCompute(HandlerMacStep):
    """ONEX entry-point wrapper for HandlerMacStep."""


__all__ = ["NodeMacStepCompute"]
