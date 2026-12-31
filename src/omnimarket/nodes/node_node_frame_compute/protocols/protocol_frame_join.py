# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operation that writes one node from several layout requests."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join import (
    ModelNodeFrameJoinRequest,
)


@runtime_checkable
class ProtocolFrameJoin(Protocol):
    """One method: the join handler's ``handle``."""

    def handle(self, request: ModelNodeFrameJoinRequest) -> ModelNodeFrameComputeResult:
        """Answer the joined node's files, or one refusal."""
