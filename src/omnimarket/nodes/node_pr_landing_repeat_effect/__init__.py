# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Long running landing passes node: the declared passes once per slot, in one process (OMN-28101)."""

from omnimarket.nodes.node_pr_landing_repeat_effect.handlers.handler_landing_repeat import (
    HandlerLandingRepeat,
)

__all__ = ["HandlerLandingRepeat"]
