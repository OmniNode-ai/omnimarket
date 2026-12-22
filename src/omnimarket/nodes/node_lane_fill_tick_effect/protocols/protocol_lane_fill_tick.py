# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams of the lane fill tick: what it reads and what it places with (OMN-28003)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLaunch,
    ModelLaneQueueLine,
    ModelLaneQueuePlan,
    ModelLaneQueueSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_settlement_compute.models.model_lane_settlement import (
    ModelLaneSettlement,
)

#: Places one line and answers the runner's exit code and output; None when it gave no answer in its time.
Placer = Callable[[ModelLaneQueueLine], tuple[int, str] | None]


class ProtocolLaneRowsReader(Protocol):
    """Reads the lanes of the lookback from the ledger over the bus; raises ``LaneQueueInputError`` when it cannot."""

    def __call__(self, since: datetime, until: datetime, /) -> ModelLaneRows: ...


class ProtocolLaneSettler(Protocol):
    """Reads the lab hosts' live runs and writes the TERMINAL of each claimed run that ended without one; raises
    ``LaneQueueInputError`` when no host answers."""

    def __call__(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement: ...


class ProtocolPlacerFactory(Protocol):
    """Builds the placer for these settings, or raises ``LaneQueueInputError`` naming what this host lacks."""

    def __call__(self, settings: ModelLaneQueueSettings, /) -> Placer: ...


class ProtocolSettingsReader(Protocol):
    """Reads the operator's placement settings from the queue's store; raises ``LaneQueueInputError`` when it cannot."""

    def __call__(self) -> ModelLaneQueueSettings: ...


class ProtocolLanePlanner(Protocol):
    """Leases this pass's lines: the room, the lanes read, and the placer's run id are already bound."""

    def __call__(self, room: int, lanes: ModelLaneRows, /) -> ModelLaneQueuePlan: ...


class ProtocolLaneLauncher(Protocol):
    """Places the leased lines and settles each, until ``fill`` are placed or the pass's last start time."""

    def __call__(
        self, plan: ModelLaneQueuePlan, place: Placer, fill: int, /
    ) -> ModelLaneQueueLaunch: ...
