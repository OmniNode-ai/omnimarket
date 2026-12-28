# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Capture of OpenJarvis turns onto the bus."""

from omnimarket.nodes.node_jarvis_turn_capture_effect.handlers.handler_jarvis_turn_capture import (
    HandlerJarvisTurnCapture,
)


class NodeJarvisTurnCaptureEffect(HandlerJarvisTurnCapture):
    """ONEX entry point."""


__all__ = ["HandlerJarvisTurnCapture", "NodeJarvisTurnCaptureEffect"]
