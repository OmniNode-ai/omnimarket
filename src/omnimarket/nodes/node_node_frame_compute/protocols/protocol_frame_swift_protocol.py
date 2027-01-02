# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operation that writes a contract as a Swift protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift_protocol import (
    ModelNodeFrameSwiftProtocolRequest,
    ModelNodeFrameSwiftProtocolResult,
)


@runtime_checkable
class ProtocolFrameSwiftProtocol(Protocol):
    """One method: the handler's ``handle``."""

    def handle(
        self, request: ModelNodeFrameSwiftProtocolRequest
    ) -> ModelNodeFrameSwiftProtocolResult:
        """Answer the Swift protocol, or the refusal."""
