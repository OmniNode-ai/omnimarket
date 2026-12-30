# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live state a compact session start prints: active work, open inbox, recent rulings."""

from omnimarket.nodes.node_compact_live_state_effect.handlers import (
    HandlerCompactLiveState,
)


class NodeCompactLiveStateEffect(HandlerCompactLiveState):
    """ONEX entry point."""


__all__ = ["HandlerCompactLiveState", "NodeCompactLiveStateEffect"]
