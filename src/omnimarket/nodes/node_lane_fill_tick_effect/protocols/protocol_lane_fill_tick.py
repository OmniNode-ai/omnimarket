# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams of the lane fill tick: what it reads and what it places with (OMN-28003)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from omnimarket.models.lane_settlement import (
    ModelLaneSettlement,
)
from omnimarket.models.model_lab_pool_place import (
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    ModelQueueBackfillResult,
)
from omnimarket.models.unworked_repair import (
    ModelUnworkedRepairPlan,
    ModelUnworkedRepairPlanRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLaunch,
    ModelLaneQueueLine,
    ModelLaneQueuePlan,
    ModelLaneQueueSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
    ModelFloorPlan,
    ModelFloorPlanRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_host_idle import (
    ModelHostIdlePlan,
    ModelHostIdleRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChangePlan,
    ModelOpenChangePlanRequest,
)


class ProtocolReportQueue(Protocol):
    """What the waiting report reads and writes of the lane queue's store."""

    def document(self, item: str) -> str | None: ...

    def put_document(self, item: str, text: str) -> None: ...

    def rows(self) -> dict[str, dict[str, Any]]: ...

    def row(self, item: str) -> dict[str, Any] | None: ...

    def pending(
        self, rows: Mapping[str, Mapping[str, Any]] | None = None
    ) -> Sequence[str]: ...

    def is_p0(self, item: str) -> bool: ...

    def retire(self, item: str, placer: str, reason: str) -> bool: ...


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


class ProtocolHeldLineQueue(Protocol):
    """What the plan step asks of the fill queue to read a waiting line and to keep it stored."""

    def rows(self) -> dict[str, dict[str, Any]]: ...

    def pending(
        self, rows: Mapping[str, Mapping[str, Any]] | None = None
    ) -> Sequence[str]: ...

    def document(self, item: str) -> str | None: ...

    def lease(self, item: str, placer: str) -> bool: ...

    def release(
        self,
        item: str,
        placer: str,
        reason: str,
        *,
        delay_seconds: int,
        counted: bool,
    ) -> bool: ...


class ProtocolPoolPlaceJudge(Protocol):
    """The pool placement's admit or refuse per host, from the advertisements."""

    def handle(self, request: ModelLabPoolPlaceRequest) -> ModelPlacement: ...


class ProtocolBusLaneTable(Protocol):
    """The part of the lab host table the plan step reads: the bus lane the capacity advertisements are on."""

    @property
    def bus_lane(self) -> str | None: ...


class ProtocolLaneLauncher(Protocol):
    """Places the leased lines and settles each, until ``fill`` are placed or the pass's last start time, never with more
    than ``limit`` placed or being placed."""

    def __call__(
        self, plan: ModelLaneQueuePlan, place: Placer, fill: int, limit: int, /
    ) -> ModelLaneQueueLaunch: ...


class ProtocolFloorKeeper(Protocol):
    """The floor step of a pass that read the count: derives lines and raises the alarm."""

    def __call__(
        self, request: ModelFloorBackfillRequest, /
    ) -> ModelFloorBackfillResult: ...


class ProtocolFloorDecision(Protocol):
    """Decides what the floor step does from what was read."""

    def handle(self, request: ModelFloorPlanRequest) -> ModelFloorPlan: ...


class ProtocolOpenChangeDecision(Protocol):
    """Chooses the open pull requests that need a line, in the order of work."""

    def handle(self, request: ModelOpenChangePlanRequest) -> ModelOpenChangePlan: ...


class ProtocolUnworkedRepairDecision(Protocol):
    """Chooses the noticed, unworked changes that need a repair line."""

    def handle(
        self, request: ModelUnworkedRepairPlanRequest
    ) -> ModelUnworkedRepairPlan: ...


class ProtocolOpenChangeStep(Protocol):
    """Stores a line per open change with no worker; answers the lanes stored, the skips and the unread sources."""

    def __call__(
        self, claimed_tickets: tuple[str, ...], until: datetime, floor: int, /
    ) -> tuple[tuple[str, ...], dict[str, int], tuple[str, ...]]: ...


class ProtocolHostIdleDecision(Protocol):
    """Decides which placement hosts took no lane while lines waited."""

    def handle(self, request: ModelHostIdleRequest) -> ModelHostIdlePlan: ...


class ProtocolQueueBackfill(Protocol):
    """The queue backfill compute: ticket facts in, queue lines out."""

    def handle(
        self, request: ModelQueueBackfillRequest
    ) -> ModelQueueBackfillResult: ...
