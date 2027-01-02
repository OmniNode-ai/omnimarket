# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the queue door asks about a brief's declaring lines."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_brief_lines import (
    ModelQueueBriefLinesRequest,
    ModelQueueBriefLinesResult,
)

__all__ = ["ProtocolQueueBriefLines"]


class ProtocolQueueBriefLines(Protocol):
    """Refuse a queue line for what its declaring lines show."""

    def handle(
        self, request: ModelQueueBriefLinesRequest
    ) -> ModelQueueBriefLinesResult: ...
