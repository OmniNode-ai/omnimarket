# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolQueueBriefLines`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_brief_lines import (
    HandlerQueueBriefLines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_brief_lines import (
    ProtocolQueueBriefLines,
)

QUEUE_BRIEF_LINES: Final[ProtocolQueueBriefLines] = HandlerQueueBriefLines()

__all__ = ["QUEUE_BRIEF_LINES"]
