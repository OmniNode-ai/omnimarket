# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operation that writes a node's frame from its one protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)


@runtime_checkable
class ProtocolFrameCompute(Protocol):
    """One method: the frame handler's ``handle``."""

    def handle(
        self, request: ModelNodeFrameComputeRequest
    ) -> ModelNodeFrameComputeResult:
        """Answer the written frame, or the refusals."""
