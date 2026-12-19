# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_queue_status_readings_effect: the three queue-status readings, detached from the tick."""

from omnimarket.nodes.node_queue_status_readings_effect.handlers.handler_queue_status_readings import (
    HandlerQueueStatusReadings,
)

__all__ = ["HandlerQueueStatusReadings", "NodeQueueStatusReadingsEffect"]


class NodeQueueStatusReadingsEffect(HandlerQueueStatusReadings):
    """ONEX entry-point wrapper for HandlerQueueStatusReadings."""
