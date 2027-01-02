# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local compute profile expansion and rendering."""

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_profile import (
    ModelNodeFrameProfileRequest,
)


@runtime_checkable
class ProtocolFrameProfile(Protocol):
    """Produce the finished tree and proposed registration, or a refusal."""

    def handle(
        self, request: ModelNodeFrameProfileRequest
    ) -> ModelNodeFrameComputeResult: ...
