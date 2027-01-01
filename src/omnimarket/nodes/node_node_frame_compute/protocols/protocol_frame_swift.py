# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operation that writes a contract's models as Swift types."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
    ModelNodeFrameSwiftResult,
)


@runtime_checkable
class ProtocolFrameSwift(Protocol):
    """One method: the Swift handler's ``handle``."""

    def handle(self, request: ModelNodeFrameSwiftRequest) -> ModelNodeFrameSwiftResult:
        """Answer the Swift text, or the refusal."""
