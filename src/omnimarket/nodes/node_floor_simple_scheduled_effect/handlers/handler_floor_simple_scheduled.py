# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The simple floor on the runtime's schedule (OMN-23072, slice 1).

handle takes the runtime tick. A tick inside the overlay's interval returns nothing and does not move the
last-run time; the tick that is due reads the inputs through the reading source, computes the document with the floor
compute and returns it for the runtime to publish. Nothing here names a cadence, a path or a host.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast, runtime_checkable

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.handlers.floor_projection import projection_payload
from omnimarket.handlers.floor_projection.snapshot_source import (
    BusPositionSnapshotSource,
    ProtocolSnapshotSource,
    ProtocolTopicEndReader,
)
from omnimarket.handlers.node_overlay_reader import (
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayError,
)
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.floor_17a import ModelFloorSimpleInput, ModelFloorSimpleOverlay
from omnimarket.models.floor_17a.model_floor_document_event import (
    ModelFloorScheduleOverlay,
    ModelFloorSimpleDocumentEvent,
)
from omnimarket.models.floor_projection import ModelFloorProjectionReadOverlay
from omnimarket.models.work_state_projection.enum_work_state_source import (
    EnumWorkStateSource,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers import (
    FloorProjectionReadPass,
)
from omnimarket.nodes.node_floor_simple_compute.handlers.handler_floor_simple import (
    HandlerFloorSimple,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.integration_source import (
    read_integration,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.sources import (
    read_delegation_tickets,
    work_state_from_payload,
    work_state_lanes,
    work_state_unticketed_prs,
)

SCHEDULE_OVERLAY_ID = "node_floor_simple_scheduled_effect"
SCHEDULE_OVERLAY_FILE_ENV = "ONEX_FLOOR_SCHEDULE_OVERLAY"
FLOOR_OVERLAY_FILE_ENV = "ONEX_FLOOR_SIMPLE_OVERLAY"
PROJECTION_OVERLAY_ID = "node_floor_projection_read_effect"
PROJECTION_OVERLAY_FILE_ENV = "ONEX_FLOOR_PROJECTION_OVERLAY"
WORK_STATE_PROJECTION = "work_state"
INTEGRATION_PROJECTION = "integration"


@runtime_checkable
class ProtocolFloorReadingSource(Protocol):
    """One read of the floor's inputs for one cycle."""

    async def read(
        self, now: datetime, overlay: ModelFloorSimpleOverlay
    ) -> ModelFloorSimpleInput: ...


class UnreadFloorReadings:
    """The in-memory default profile: nothing was read, so the compute draws every source as unread."""

    async def read(
        self, now: datetime, overlay: ModelFloorSimpleOverlay
    ) -> ModelFloorSimpleInput:
        return self.unread(now, overlay)

    def unread(
        self, now: datetime, overlay: ModelFloorSimpleOverlay
    ) -> ModelFloorSimpleInput:
        """The same input with no event loop needed."""
        return ModelFloorSimpleInput(
            now=now,
            overlay=overlay,
            open_prs=None,
            open_prs_before=None,
            merges_in_window=None,
            watcher_read_at=None,
            slots_working=None,
            slots_total=None,
            record_read_at=None,
            lab=None,
            receipts=None,
            go_given_through=None,
        )


class HandlerFloorSimpleScheduled:
    """Gate on the schedule, read, compute, return the document event."""

    def __init__(
        self,
        *,
        schedule: ModelFloorScheduleOverlay | None = None,
        floor_overlay: ModelFloorSimpleOverlay | None = None,
        source: ProtocolFloorReadingSource | None = None,
        environ: Mapping[str, str] | None = None,
        # No default: the handler resolver injects the runtime's bus only into a required parameter.
        event_bus: object | None,
    ) -> None:
        self._schedule = schedule
        self._floor_overlay = floor_overlay
        self._source: ProtocolFloorReadingSource | None = source
        self._event_bus = event_bus
        self._projection_overlay: ModelFloorProjectionReadOverlay | None = None
        self._environ = environ
        self._last_run: datetime | None = None
        self._refusals = ScheduledOverlayRefusalLatch(SCHEDULE_OVERLAY_ID)

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def _schedule_overlay(self) -> ModelFloorScheduleOverlay:
        if self._schedule is None:
            self._schedule = load_structured_overlay(
                SCHEDULE_OVERLAY_ID,
                ModelFloorScheduleOverlay,
                self._env(),
                file_env=SCHEDULE_OVERLAY_FILE_ENV,
            )
        return self._schedule

    def _floor(self, schedule: ModelFloorScheduleOverlay) -> ModelFloorSimpleOverlay:
        if self._floor_overlay is None:
            self._floor_overlay = load_structured_overlay(
                schedule.floor_overlay_id,
                ModelFloorSimpleOverlay,
                self._env(),
                file_env=FLOOR_OVERLAY_FILE_ENV,
            )
        return self._floor_overlay

    async def _read(
        self,
        schedule: ModelFloorScheduleOverlay,
        now: datetime,
        floor_overlay: ModelFloorSimpleOverlay,
    ) -> ModelFloorSimpleInput:
        """The inputs from the source the schedule overlay's ``reading_source`` names; an injected one wins."""
        if self._source is not None:
            return await self._source.read(now, floor_overlay)
        if schedule.reading_source == "unread":
            return await UnreadFloorReadings().read(now, floor_overlay)
        if schedule.reading_source != "projection":
            raise NodeOverlayError(
                f"reading_source {schedule.reading_source} is not a known profile"
            )
        overlay = self._reader_overlay()
        return await self._read_projections(
            now, floor_overlay, overlay, self._bus_snapshots(overlay)
        )

    def _bus_snapshots(
        self, overlay: ModelFloorProjectionReadOverlay
    ) -> ProtocolSnapshotSource:
        """By position on the runtime's own bus, which is used here and never closed: the reader overlay's bus fields are
        not used, no broker or credential is named and no consumer group is made."""
        bus = self._event_bus
        if bus is None:
            raise NodeOverlayError(
                "reading_source projection needs the runtime's event bus"
            )
        return BusPositionSnapshotSource(
            open_bus=lambda: nullcontext(bus),
            reader_of=lambda held: cast(
                "ProtocolTopicEndReader", bind_bus_record_reader(held)
            ),
            timeout_s=overlay.read_window_s,
        )

    def _reader_overlay(self) -> ModelFloorProjectionReadOverlay:
        if self._projection_overlay is None:
            self._projection_overlay = load_structured_overlay(
                PROJECTION_OVERLAY_ID,
                ModelFloorProjectionReadOverlay,
                self._env(),
                file_env=PROJECTION_OVERLAY_FILE_ENV,
            )
        return self._projection_overlay

    async def _read_projections(
        self,
        now: datetime,
        floor_overlay: ModelFloorSimpleOverlay,
        overlay: ModelFloorProjectionReadOverlay,
        source: ProtocolSnapshotSource,
    ) -> ModelFloorSimpleInput:
        """The lane list and the integration list off the bus; every other input stays unread and no file is opened.

        Each topic is judged against its own bound from the reader overlay and read unknown when it is older, absent or
        not the shape. A ledger entry in the work-state projection's unread marks the lane list unread.
        """
        wanted = {
            projection_id: spec
            for projection_id, spec in overlay.projections.items()
            if projection_id in (WORK_STATE_PROJECTION, INTEGRATION_PROJECTION)
        }
        bundle = await FloorProjectionReadPass(
            source=source,
            overlay=overlay.model_copy(update={"projections": wanted}),
            clock=lambda: now,
        ).handle()
        work_state_projection = projection_payload(bundle, WORK_STATE_PROJECTION, now)
        work_state = work_state_from_payload(work_state_projection.payload)
        lane_list_unread = work_state is not None and any(
            entry.startswith(f"{EnumWorkStateSource.LEDGER.value}:")
            for entry in work_state.unread
        )
        integration = read_integration(bundle, INTEGRATION_PROJECTION, now)
        delegation_spec = floor_overlay.causes.delegation_idle
        delegation_tickets = (
            read_delegation_tickets(work_state, delegation_spec)
            if delegation_spec is not None and not lane_list_unread
            else None
        )
        unread = await UnreadFloorReadings().read(now, floor_overlay)
        return unread.model_copy(
            update={
                "lane_list_read_at": None
                if lane_list_unread or work_state is None
                else work_state_projection.as_of,
                "lane_list_unread_reason": (
                    "the work-state projection could not read its ledger source"
                    if lane_list_unread
                    else ""
                    if work_state is not None
                    else work_state_projection.reason
                    or "the payload is not a work-state projection"
                ),
                "lanes": ()
                if lane_list_unread or not work_state
                else work_state_lanes(work_state),
                "unticketed_prs": work_state_unticketed_prs(work_state)
                if work_state
                else (),
                "delegation_tickets": delegation_tickets,
                "integration": integration,
                "sources_read": {
                    "work_state_projection": work_state is not None,
                    "integration_projection": integration.status == "read",
                    **(
                        {"delegation_tickets": delegation_tickets is not None}
                        if delegation_spec is not None
                        else {}
                    ),
                    **({"lane_list": False} if lane_list_unread else {}),
                },
            }
        )

    async def handle(
        self, request: ModelRuntimeTick
    ) -> ModelFloorSimpleDocumentEvent | None:
        try:
            schedule = self._schedule_overlay()
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        now = request.now.astimezone(UTC)
        last = self._last_run
        if last is not None and (now - last) < timedelta(
            seconds=schedule.run_interval_seconds
        ):
            return None
        try:
            floor_overlay = self._floor(schedule)
            readings = await self._read(schedule, now, floor_overlay)
        except NodeOverlayError as exc:
            self._refusals.refuse(exc)
            return None
        document = HandlerFloorSimple().handle(readings)
        self._last_run = now
        self._refusals.recovered()
        return ModelFloorSimpleDocumentEvent(
            computed_at=now, document=document, tick_id=str(request.tick_id)
        )
