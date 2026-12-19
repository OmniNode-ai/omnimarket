# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing state mirror effect node: the Mac readers' path equals the lab landing controller's state (OMN-27594)."""

from .handlers.handler_landing_state_mirror import HandlerLandingStateMirror


class NodeLandingStateMirrorEffect(HandlerLandingStateMirror):
    """ONEX entry point for the local handler."""


__all__ = ["HandlerLandingStateMirror", "NodeLandingStateMirrorEffect"]
