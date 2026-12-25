# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The routing tier a pinned Claude API backend is walked in (OMN-27099)."""

from __future__ import annotations

from omnimarket.models.delegation.wire import ModelRoutingTier


class ModelClaudeApiPinTier(ModelRoutingTier):
    """A tier that exists only for one request's pin on a declared Claude API backend.

    It is never part of the ladder. It is always a paid tier: the backend is a
    metered hosted API whose declaration carries no price, so it declares no cost
    model (the cost reads as unmeasured rather than as another tier's rate).
    """
