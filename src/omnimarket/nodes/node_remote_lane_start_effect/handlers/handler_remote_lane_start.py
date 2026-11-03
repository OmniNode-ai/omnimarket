# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The remote-lane start effect handler: boot-resolvable from the container alone.

The constructor takes only the injectable ``container`` so the runtime can build the handler at
boot (OMN-13551). The lane-host transport (ProtocolLaneHostTransport, declared in omnibase_spi)
is resolved from the container at the effect boundary inside ``handle()``; the ``remote_lane_start``
overlay is read there too. The operations themselves are ``LaneHostOperations``, which takes the
transport in its constructor and is what the golden tests construct with fakes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnibase_spi.protocols.lane import ProtocolLaneHostTransport

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    OVERLAY_ID,
    ModelRemoteLaneStartEffectOverlay,
)
from omnimarket.nodes.node_remote_lane_start_effect.operations.lane_host_operations import (
    LaneHostOperations,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class HandlerRemoteLaneStart:
    """EFFECT handler: one action on a lane's host through the container's transport."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        key: Any = ProtocolLaneHostTransport
        transport: ProtocolLaneHostTransport = self._container.get_service(key)
        overlay = load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartEffectOverlay)
        return LaneHostOperations(transport, overlay).handle(request)
