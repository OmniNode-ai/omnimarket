# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the handler bound to node_brief_prerequisites_compute."""

from __future__ import annotations

from omnimarket.nodes.node_brief_prerequisites_compute.handlers.handler_brief_prerequisites import (
    HandlerBriefPrerequisites,
)

__all__ = ["create_handler_brief_prerequisites"]


def create_handler_brief_prerequisites() -> HandlerBriefPrerequisites:
    """Build the node handler with its bound dependencies."""
    return HandlerBriefPrerequisites()
