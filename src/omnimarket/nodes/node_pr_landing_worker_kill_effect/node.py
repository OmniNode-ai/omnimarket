# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Canonical effect entry point; the handler owns the process-table rules."""

from omnimarket.nodes.node_pr_landing_worker_kill_effect.handlers.handler_pr_landing_worker_kill import (
    HandlerPrLandingWorkerKill,
)


class NodePrLandingWorkerKillEffect(HandlerPrLandingWorkerKill):
    """Kill landing fix workers and stray tagged processes on the host that started them."""
