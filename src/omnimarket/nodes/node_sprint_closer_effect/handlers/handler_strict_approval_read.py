# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's strict read of the stored live write approval, as the node's handler (OMN-28562)."""

from __future__ import annotations

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    strict_read,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelLiveApprovalReading,
    ModelStrictApprovalReadRequest,
)


class HandlerStrictApprovalRead:
    """One read per request; it keeps nothing between two."""

    def handle(
        self, request: ModelStrictApprovalReadRequest
    ) -> ModelLiveApprovalReading:
        return strict_read(request.floor_revision, request.bus_lane)


__all__ = ["HandlerStrictApprovalRead"]
