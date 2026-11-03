# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane leader handler: boot-resolvable from the container alone.

The constructor takes only the injectable ``container`` so the runtime can build the handler at
boot (OMN-13551). The four seams (ProtocolLaneHostPool, ProtocolLaneHostTransport,
ProtocolWorkLedgerStore, ProtocolClock, all declared in omnibase_spi) are resolved from the
container at the effect boundary inside ``handle()``. The sequence itself is ``LaneStartLeader``
(``orchestration/leader.py``), which takes the seams in its constructor and is what the golden
tests construct with fakes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from omnibase_spi.protocols.lane import (
    ProtocolLaneHostPool,
    ProtocolLaneHostTransport,
    ProtocolWorkLedgerStore,
)

from omnimarket.nodes.node_remote_lane_start_orchestrator.container.container_lane_start import (
    compose_leader,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    ModelRemoteLaneStartRunRequest,
    ModelRemoteLaneStartRunResult,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class HandlerRemoteLaneStartOrchestrator:
    """ORCHESTRATOR handler: lead one lane run over the container's seams."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelRemoteLaneStartRunRequest
    ) -> ModelRemoteLaneStartRunResult:
        pool_key: Any = ProtocolLaneHostPool
        transport_key: Any = ProtocolLaneHostTransport
        store_key: Any = ProtocolWorkLedgerStore
        clock_key: Any = ProtocolClock
        pool: ProtocolLaneHostPool = self._container.get_service(pool_key)
        transport: ProtocolLaneHostTransport = self._container.get_service(
            transport_key
        )
        store: ProtocolWorkLedgerStore = self._container.get_service(store_key)
        clock: ProtocolClock = self._container.get_service(clock_key)
        return compose_leader(
            pool=pool, transport=transport, store=store, clock=clock
        ).handle(request)
