# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operation that writes a frame's files at declared places."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)


@runtime_checkable
class ProtocolFrameLayout(Protocol):
    """One method: the layout handler's ``handle``."""

    def handle(
        self, request: ModelNodeFrameLayoutRequest
    ) -> ModelNodeFrameComputeResult:
        """Answer the written files, or the refusals."""
