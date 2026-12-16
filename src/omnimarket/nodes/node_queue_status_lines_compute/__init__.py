# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three queue-status lines, computed from the readings files the readings node wrote (OMN-26408)."""

from .handlers.handler_queue_status_lines import HandlerQueueStatusLines


class NodeQueueStatusLinesCompute(HandlerQueueStatusLines):
    """Registered ONEX node."""
