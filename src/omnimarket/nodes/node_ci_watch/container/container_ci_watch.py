# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds node_ci_watch handlers."""

from __future__ import annotations

from omnimarket.nodes.node_ci_watch.handlers.handler_ci_watch import HandlerCiWatch


def build_handler_ci_watch() -> HandlerCiWatch:
    """Build the CI watcher with its constructor defaults."""
    return HandlerCiWatch()
