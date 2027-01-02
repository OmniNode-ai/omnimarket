# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``claude_api_credits`` setting reader (OMN-27099)."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.handlers.routing.routing_tiers_path import load_claude_api_credits
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)

CreditsReader = Callable[[], ModelClaudeApiCreditsOverlay]

__all__ = [
    "CreditsReader",
    "load_claude_api_credits",
]
